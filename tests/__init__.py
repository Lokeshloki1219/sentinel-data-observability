# Tests
import os

os.environ["SLACK_WEBHOOK_URL"] = ""  # before sentinel reads .env: a test must never post to a real channel
