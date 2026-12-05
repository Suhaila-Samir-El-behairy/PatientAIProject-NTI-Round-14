"""Locust load test against a running server (real LLM, real network).

    pip install '.[load]'
    STAFF_API_KEY=... RATE_LIMIT_PER_MINUTE=0 CHAT_PHONE_VERIFICATION=false uvicorn apps.api.main:app
    locust -f scripts/locustfile.py --host http://localhost:8000 -u 50 -r 5 -t 3m --headless

Uses Gemini quota (one extraction call per patient). Check p95 for /chat in the summary
(budget < 3 s, docs section 14).
"""
import random

from locust import HttpUser, between, task

COMPLAINTS = ["عندي سخونية وكحة من يومين", "I have had a sore throat for 3 days",
              "ضهري بيوجعني من أسبوع", "burning when I pee since yesterday", "مغص جامد من الصبح"]


class Patient(HttpUser):
    wait_time = between(2, 6)          # people read and type

    @task
    def journey(self):
        phone = f"015{random.randint(0, 99_999_999):08d}"
        r = self.client.post("/chat", json={"text": random.choice(COMPLAINTS), "phone": phone}, name="/chat")
        if r.status_code != 200:
            return
        sid = r.json()["session_id"]
        for text in ("ايوه", "1"):
            r = self.client.post("/chat", json={"session_id": sid, "text": text}, name="/chat")
            if r.status_code != 200 or r.json()["end_session"]:
                return
