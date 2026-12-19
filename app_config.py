import os

from dotenv import load_dotenv
from google.cloud import firestore


load_dotenv()

db = firestore.Client.from_service_account_json("credenciales_google.json")

CALENDAR_CONTEXT_URL = os.getenv("CALENDAR_CONTEXT_URL")
SCHEDULE_ACTION_URL = os.getenv("SCHEDULE_ACTION_URL")
MEASUREMENT_COMPLETED_URL = os.getenv("MEASUREMENT_COMPLETED_URL")

PROACTIVE_CONTEXT_URL = os.getenv("PROACTIVE_CONTEXT_URL")