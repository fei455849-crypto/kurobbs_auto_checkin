import os
import sys
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

import requests
from loguru import logger
from pydantic import BaseModel, Field

from ext_notification import NotificationService
from logging_utils import configure_logger
from settings import Settings, SettingsError, parse_bool


class Response(BaseModel):
    code: int = Field(..., alias="code", description="返回值")
    msg: str = Field(..., alias="msg", description="提示信息")
    success: Optional[bool] = Field(None, alias="success", description="token有时才有")
    data: Optional[Any] = Field(None, alias="data", description="请求成功才有")


class KurobbsClientException(Exception):
    """Custom exception for Kurobbs client errors."""


class KurobbsClient:
    FIND_ROLE_LIST_API_URL = "https://api.kurobbs.com/gamer/role/default"
    SIGN_URL = "https://api.kurobbs.com/encourage/signIn/v2"
    USER_SIGN_URL = "https://api.kurobbs.com/user/signIn"
    USER_MINE_URL = "https://api.kurobbs.com/user/mineV2"
    TASK_PROCESS_URL = "https://api.kurobbs.com/encourage/level/getTaskProcess"
    SHARE_TASK_URL = "https://api.kurobbs.com/encourage/level/shareTask"
    FORUM_LIST_URL = "https://api.kurobbs.com/forum/list"
    POST_DETAIL_URL = "https://api.kurobbs.com/forum/getPostDetail"
    FORUM_LIKE_URL = "https://api.kurobbs.com/forum/like"
    GAME_ID = 3
    FORUM_ID = 9

    def __init__(self, token: str):
        if not token:
            raise KurobbsClientException("TOKEN is required to call Kurobbs APIs.")

        self.token = token
        self.session = requests.Session()
        self.session.headers.update(
            {
                "osversion": "Android",
                "devcode": "2fba3859fe9bfe9099f2696b8648c2c6",
                "countrycode": "CN",
                "ip": "10.0.2.233",
                "model": "2211133C",
                "source": "android",
                "lang": "zh-Hans",
                "version": "1.0.9",
                "versioncode": "1090",
                "token": self.token,
                "content-type": "application/x-www-form-urlencoded; charset=utf-8",
                "accept-encoding": "gzip",
                "user-agent": "okhttp/3.10.0",
            }
        )
        self.result: Dict[str, str] = {}
        self.exceptions: List[Exception] = []

    @staticmethod
    def _ensure_success(response: Response, action: str) -> None:
        if response.code != 200 or response.success is False:
            raise KurobbsClientException(f"{action} failed: {response.msg}")

    def _post(self, url: str, data: Dict[str, Any]) -> Response:
        """Make a POST request to the specified URL with the given data."""
        try:
            response = self.session.post(url, data=data, timeout=15)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise KurobbsClientException(f"Request to {url} failed: {exc}") from exc

        try:
            res = Response.model_validate_json(response.content)
        except Exception as exc:  # noqa: BLE001
            raise KurobbsClientException(f"Failed to parse response from {url}") from exc

        logger.debug(
            "POST {} -> code={}, success={}, msg={}",
            url,
            res.code,
            res.success,
            res.msg,
        )
        if res.code == 220:
            raise KurobbsClientException(
                "TOKEN 已失效或过期，请更新仓库 GitHub Actions Secret TOKEN。"
            )
        return res

    def get_mine_info(self, type: int = 1) -> Dict[str, Any]:
        """Get mine info."""
        res = self._post(self.USER_MINE_URL, {"type": type})
        if not res.data:
            raise KurobbsClientException("User info is missing in response.")
        return res.data

    def get_user_game_list(self, user_id: int) -> Dict[str, Any]:
        """Get the list of games for the user."""
        res = self._post(self.FIND_ROLE_LIST_API_URL, {"queryUserId": user_id})
        if not res.data:
            raise KurobbsClientException("User game list is missing in response.")
        return res.data

    def checkin(self) -> Response:
        """Perform the check-in operation."""
        mine_info = self.get_mine_info()
        user_game_list = self.get_user_game_list(user_id=mine_info.get("mine", {}).get("userId", 0))

        beijing_tz = ZoneInfo("Asia/Shanghai")
        beijing_time = datetime.now(beijing_tz)

        role_list = user_game_list.get("defaultRoleList") or []
        if not role_list:
            raise KurobbsClientException("No default role found for the user.")
        role_info = role_list[0]

        data = {
            "gameId": role_info.get("gameId", 2),
            "serverId": role_info.get("serverId"),
            "roleId": role_info.get("roleId", 0),
            "userId": role_info.get("userId", 0),
            "reqMonth": f"{beijing_time.month:02d}",
        }
        return self._post(self.SIGN_URL, data)

    def sign_in(self) -> Response:
        """Perform the sign-in operation."""
        return self._post(self.USER_SIGN_URL, {"gameId": 2})

    def get_daily_task_process(self, user_id: int) -> Dict[str, Any]:
        response = self._post(self.TASK_PROCESS_URL, {"gameId": 0, "userId": user_id})
        self._ensure_success(response, "Getting daily task progress")
        if not isinstance(response.data, dict):
            raise KurobbsClientException("Daily task progress is missing in response.")
        return response.data

    def get_forum_posts(self, page_index: int) -> List[Dict[str, Any]]:
        response = self._post(
            self.FORUM_LIST_URL,
            {
                "forumId": self.FORUM_ID,
                "gameId": self.GAME_ID,
                "pageIndex": page_index,
                "pageSize": 20,
                "searchType": 1,
                "timeType": 0,
                "topicId": 0,
            },
        )
        self._ensure_success(response, "Getting forum posts")
        posts = (response.data or {}).get("postList")
        if not isinstance(posts, list):
            raise KurobbsClientException("Forum post list is missing in response.")
        return posts

    def view_post(self, post_id: str) -> Response:
        return self._post(
            self.POST_DETAIL_URL,
            {"isOnlyPublisher": 0, "postId": post_id, "showOrderType": 2},
        )

    def like_post(self, post: Dict[str, Any]) -> Response:
        return self._post(
            self.FORUM_LIKE_URL,
            {
                "forumId": post.get("gameForumId", self.FORUM_ID),
                "gameId": post.get("gameId", self.GAME_ID),
                "likeType": 1,
                "operateType": 1,
                "postCommentId": 0,
                "postCommentReplyId": 0,
                "postId": post["postId"],
                "postType": post.get("postType", 1),
                "toUserId": post["userId"],
            },
        )

    def share_daily_task(self) -> Response:
        return self._post(self.SHARE_TASK_URL, {"gameId": self.GAME_ID})

    @staticmethod
    def _remaining_for_task(
        daily_tasks: List[Dict[str, Any]],
        remark: str,
    ) -> int:
        task = next((item for item in daily_tasks if item.get("remark") == remark), None)
        if task is None:
            raise KurobbsClientException(f"Daily task is missing: {remark}")
        return max(0, int(task.get("needActionTimes", 0)) - int(task.get("completeTimes", 0)))

    def _process_daily_missions(self) -> None:
        mine_info = self.get_mine_info()
        user_id = mine_info.get("mine", {}).get("userId")
        if not user_id:
            raise KurobbsClientException("User ID is missing; cannot process daily missions.")

        progress = self.get_daily_task_process(user_id)
        daily_tasks = progress.get("dailyTask")
        if not isinstance(daily_tasks, list):
            raise KurobbsClientException("Daily task list is missing in response.")

        browse_remaining = self._remaining_for_task(daily_tasks, "浏览3篇帖子")
        like_remaining = self._remaining_for_task(daily_tasks, "点赞5次")
        share_remaining = self._remaining_for_task(daily_tasks, "分享1次帖子")
        browse_completed = 0
        likes_completed = 0
        share_completed = False
        seen_post_ids = set()

        if browse_remaining or like_remaining:
            for page_index in range(1, 6):
                for post in self.get_forum_posts(page_index):
                    post_id = str(post.get("postId", ""))
                    if not post_id or post_id in seen_post_ids:
                        continue
                    seen_post_ids.add(post_id)

                    response = self.view_post(post_id)
                    self._ensure_success(response, f"Viewing post {post_id}")
                    if browse_remaining:
                        browse_remaining -= 1
                        browse_completed += 1

                    if (
                        like_remaining
                        and int(post.get("isLike", 0) or 0) == 0
                        and str(post.get("userId", "")) != str(user_id)
                        and post.get("userId") is not None
                    ):
                        response = self.like_post(post)
                        self._ensure_success(response, f"Liking post {post_id}")
                        like_remaining -= 1
                        likes_completed += 1

                    if not browse_remaining and not like_remaining:
                        break
                if not browse_remaining and not like_remaining:
                    break

        if share_remaining:
            self._ensure_success(self.share_daily_task(), "Sharing a post")
            share_remaining -= 1
            share_completed = True

        updated_tasks = self.get_daily_task_process(user_id).get("dailyTask", [])
        incomplete = []
        for remark in ("浏览3篇帖子", "点赞5次", "分享1次帖子"):
            if self._remaining_for_task(updated_tasks, remark):
                incomplete.append(remark)
        if incomplete:
            raise KurobbsClientException(
                "Could not complete daily missions: " + ", ".join(incomplete)
            )

        completed_messages = []
        if browse_completed:
            completed_messages.append(f"浏览帖子 {browse_completed} 篇")
        if likes_completed:
            completed_messages.append(f"点赞 {likes_completed} 次")
        if share_completed:
            completed_messages.append("分享帖子任务完成")
        if completed_messages:
            self.result["daily_missions"] = "、".join(completed_messages)
            logger.info("Daily missions -> {}", self.result["daily_missions"])

    def _process_sign_action(
        self,
        action_name: str,
        action_method: Callable[[], Response],
        success_message: str,
        failure_message: str,
    ):
        """Handle the common logic for sign-in actions."""
        resp = action_method()
        if resp.success:
            self.result[action_name] = success_message
            logger.info("{} -> {}", action_name, success_message)
        elif "请勿重复签到" in resp.msg:
            already_done_message = f"{success_message}（今日已完成）"
            self.result[action_name] = already_done_message
            logger.info("{} -> {}", action_name, already_done_message)
        else:
            self.exceptions.append(KurobbsClientException(f"{failure_message}, {resp.msg}"))

    def start(self):
        """Start the sign-in process."""
        self._process_sign_action(
            action_name="checkin",
            action_method=self.checkin,
            success_message="签到奖励签到成功",
            failure_message="签到奖励签到失败",
        )

        self._process_sign_action(
            action_name="sign_in",
            action_method=self.sign_in,
            success_message="社区签到成功",
            failure_message="社区签到失败",
        )

        self._process_daily_missions()
        self._log()

    @property
    def msg(self) -> str:
        return ", ".join(self.result.values()) + "!" if self.result else ""

    def _log(self):
        """Log the results and raise exceptions if any."""
        if msg := self.msg:
            logger.info(msg)
        if self.exceptions:
            raise KurobbsClientException("; ".join(map(str, self.exceptions)))


def main():
    # Configure logging as early as possible to avoid leaking secrets in GitHub Actions logs.
    configure_logger(
        debug=parse_bool(os.getenv("DEBUG", "")),
        secrets=[
            os.getenv("TOKEN", ""),
            os.getenv("BARK_DEVICE_KEY", ""),
            os.getenv("BARK_SERVER_URL", ""),
            os.getenv("SERVER3_SEND_KEY", ""),
        ],
    )

    try:
        settings = Settings.load()
    except SettingsError as exc:
        logger.error(str(exc))
        sys.exit(1)

    notifier = NotificationService(settings)

    try:
        kurobbs = KurobbsClient(settings.token)
        kurobbs.start()
        if kurobbs.msg:
            notifier.send(kurobbs.msg)
    except KurobbsClientException as e:
        logger.error(str(e))
        notifier.send(str(e))
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        logger.exception("An unexpected error occurred: {}", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
