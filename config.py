import os
from dotenv import load_dotenv

load_dotenv()

ZOHO_CLIENT_ID = os.environ.get("ZOHO_CLIENT_ID", "")
ZOHO_CLIENT_SECRET = os.environ.get("ZOHO_CLIENT_SECRET", "")
ZOHO_REFRESH_TOKEN = os.environ.get("ZOHO_REFRESH_TOKEN", "")
ZOHO_API_DOMAIN = os.environ.get("ZOHO_API_DOMAIN", "https://www.zohoapis.com")
ZOHO_ACCOUNTS_URL = os.environ.get("ZOHO_ACCOUNTS_URL", "https://accounts.zoho.com")

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

NO_REPLY_THRESHOLD_HOURS = int(os.environ.get("NO_REPLY_THRESHOLD_HOURS", "24"))
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-key")
PORT = int(os.environ.get("PORT", "5000"))

# HelloSend History module (CustomModule23 — primary SMS log)
SMS_MODULE = "ringcentralbulksmsextensionforzohocrm__RingCentral_SMS_History"

SMS_FIELDS = ",".join([
    "Name",
    "Created_Time",
    "ringcentralbulksmsextensionforzohocrm__SMS",
    "ringcentralbulksmsextensionforzohocrm__SMS_Type",
    "ringcentralbulksmsextensionforzohocrm__SMS_Sent_Via",
    "ringcentralbulksmsextensionforzohocrm__From_Number",
    "ringcentralbulksmsextensionforzohocrm__To",
    "ringcentralbulksmsextensionforzohocrm__Contact_Lookup",
    "ringcentralbulksmsextensionforzohocrm__LeadLookup",
    "ringcentralbulksmsextensionforzohocrm__Channel",
])
