import unittest
from unittest.mock import Mock

from auto_checkin import KurobbsClient, KurobbsClientException, Response


def task_progress(browse, likes, shares):
    return {
        "dailyTask": [
            {"remark": "浏览3篇帖子", "completeTimes": browse, "needActionTimes": 3},
            {"remark": "点赞5次", "completeTimes": likes, "needActionTimes": 5},
            {"remark": "分享1次帖子", "completeTimes": shares, "needActionTimes": 1},
        ]
    }


def success_response(data=None):
    return Response(code=200, msg="请求成功", success=True, data=data)


class DailyMissionTests(unittest.TestCase):
    def setUp(self):
        self.client = KurobbsClient("test-token")
        self.client.get_mine_info = Mock(return_value={"mine": {"userId": 10}})

    def test_completes_only_remaining_actions_and_verifies_progress(self):
        self.client.get_daily_task_process = Mock(
            side_effect=[
                task_progress(browse=2, likes=4, shares=0),
                task_progress(browse=3, likes=5, shares=1),
            ]
        )
        post = {
            "postId": "123",
            "userId": "20",
            "gameForumId": 9,
            "gameId": 3,
            "postType": 1,
            "isLike": 0,
        }
        self.client.get_forum_posts = Mock(return_value=[post])
        self.client.view_post = Mock(return_value=success_response({"postDetail": {}}))
        self.client.like_post = Mock(return_value=success_response({"success": True}))
        self.client.share_daily_task = Mock(return_value=success_response())

        self.client._process_daily_missions()

        self.client.view_post.assert_called_once_with("123")
        self.client.like_post.assert_called_once_with(post)
        self.client.share_daily_task.assert_called_once_with()
        self.assertIn("浏览帖子 1 篇", self.client.result["daily_missions"])
        self.assertIn("点赞 1 次", self.client.result["daily_missions"])

    def test_skips_liked_and_own_posts(self):
        self.client.get_daily_task_process = Mock(
            side_effect=[
                task_progress(browse=3, likes=4, shares=1),
                task_progress(browse=3, likes=5, shares=1),
            ]
        )
        posts = [
            {"postId": "own", "userId": "10", "isLike": 0},
            {"postId": "liked", "userId": "20", "isLike": 1},
            {"postId": "eligible", "userId": "30", "isLike": 0},
        ]
        self.client.get_forum_posts = Mock(return_value=posts)
        self.client.view_post = Mock(return_value=success_response({"postDetail": {}}))
        self.client.like_post = Mock(return_value=success_response({"success": True}))
        self.client.share_daily_task = Mock(return_value=success_response())

        self.client._process_daily_missions()

        self.client.like_post.assert_called_once_with(posts[2])
        self.client.share_daily_task.assert_not_called()

    def test_does_not_repeat_completed_tasks(self):
        completed = task_progress(browse=3, likes=5, shares=1)
        self.client.get_daily_task_process = Mock(
            side_effect=[completed, completed]
        )
        self.client.get_forum_posts = Mock()
        self.client.view_post = Mock()
        self.client.like_post = Mock()
        self.client.share_daily_task = Mock()

        self.client._process_daily_missions()

        self.client.get_forum_posts.assert_not_called()
        self.client.view_post.assert_not_called()
        self.client.like_post.assert_not_called()
        self.client.share_daily_task.assert_not_called()

    def test_fails_when_api_does_not_record_completed_missions(self):
        self.client.get_daily_task_process = Mock(
            side_effect=[
                task_progress(browse=3, likes=5, shares=0),
                task_progress(browse=3, likes=5, shares=0),
            ]
        )
        self.client.share_daily_task = Mock(return_value=success_response())

        with self.assertRaisesRegex(KurobbsClientException, "分享1次帖子"):
            self.client._process_daily_missions()

        self.client.share_daily_task.assert_called_once_with()

    def test_treats_duplicate_sign_in_as_already_completed(self):
        response = Response(code=200, msg="请勿重复签到", success=False)

        self.client._process_sign_action(
            action_name="sign_in",
            action_method=Mock(return_value=response),
            success_message="社区签到成功",
            failure_message="社区签到失败",
        )

        self.assertEqual(self.client.result["sign_in"], "社区签到成功（今日已完成）")
        self.assertEqual(self.client.exceptions, [])

    def test_reports_invalid_token_as_actionable_error(self):
        http_response = Mock()
        http_response.content = (
            b'{"code":220,"msg":"token expired","success":false,"data":null}'
        )
        http_response.raise_for_status = Mock()
        self.client.session.post = Mock(return_value=http_response)

        with self.assertRaisesRegex(KurobbsClientException, "TOKEN 已失效或过期"):
            self.client._post("https://api.kurobbs.com/user/mineV2", {})


if __name__ == "__main__":
    unittest.main()
