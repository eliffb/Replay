import os

from dotenv import load_dotenv

from replay.settings import database_url

load_dotenv()


APP_NAME = os.environ.get("APP_NAME", "Replay")
APP_ENV = os.environ.get("APP_ENV", "dev")
DATABASE_URL = database_url()