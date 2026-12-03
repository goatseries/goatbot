import os, unittest
from unittest.mock import patch
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "x")
class RetryTests(unittest.TestCase):
    def test_extra_recipient_retried(self):
        from bot import main
        calls = []
        def send(text, chat_id=None):
            calls.append(chat_id)
            if chat_id == "42" and calls.count("42") < 3: raise ConnectionError()
        with patch.dict(os.environ, {"ALERT_EXTRA_CHAT_IDS": "42"}), patch.object(main.telegram, "send", side_effect=send), patch.object(main.time, "sleep"):
            main.alert_send("hi")
        self.assertEqual(calls.count("42"), 3)
    def test_gives_up_after_three(self):
        from bot import main
        def send(text, chat_id=None):
            if chat_id == "42": raise ConnectionError()
        with patch.dict(os.environ, {"ALERT_EXTRA_CHAT_IDS": "42"}), patch.object(main.telegram, "send", side_effect=send) as m, patch.object(main.time, "sleep"):
            main.alert_send("hi")
        self.assertEqual(m.call_count, 4)
if __name__ == "__main__": unittest.main()
