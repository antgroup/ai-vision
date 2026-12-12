"""Private assistant history over the browser API with local database fixtures."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, DataSource, Space, TraceAssistantRun
from apps.core.permissions.constants import ROLE_PERMISSIONS, TELEMETRY_TRACE_READ
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)


class TraceAssistantRunTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_local_user("analyst")
        cls.admin = create_local_user("admin")
        cls.space = Space.objects.create(
            name="Team", type=2, owner=cls.admin, creator=cls.admin
        )
        cls.member = create_test_space_member(space=cls.space, user=cls.user, role=3)
        create_test_space_member(space=cls.space, user=cls.admin, role=1)
        cls.kind = AgentTypeConfig.objects.create(
            agent_name="trial", agent_product="trial"
        )
        cls.agent = cls.new_agent(cls.space)
        for source in ("signoz", "langfuse"):
            DataSource.objects.create(
                agent_type=cls.kind,
                source_system=source,
                datasource_type="traces",
                enabled=1,
                config={"api_key": "private-source-key"},
            )

    @classmethod
    def new_agent(cls, space):
        return create_test_agent(
            space=space, agent_type=cls.kind, agent_product="trial", name="Assistant"
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = (
            f"/api/v1/spaces/{self.space.uuid}/trace-assistant/"
            f"agents/{self.agent.uuid}/signoz/runs"
        )
        self.run = {
            "scope": "session",
            "mode": "local",
            "state": "answered",
            "question": "Which traces failed?",
            "answer": "Two failures [1] [3].",
            "total_rows": 4,
            "citation_count": 2,
            "elapsed_ms": 15,
            "attached": False,
        }

    def save(self, url=None, **changes):
        response = self.client.post(url or self.url, self.run | changes, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["code"], 0)
        return response.data["data"]

    def test_save_feedback_read_and_delete(self):
        self.assertEqual(
            self.client.get(self.url).data["data"], {"items": [], "limit": 40}
        )
        first = self.save()
        second = self.save(
            mode="model",
            scope="spans",
            state="insufficient",
            question="查询过程是否完整？",
            answer="无法根据已加载的记录判断。",
            citation_count=0,
        )
        expected = {key: value for key, value in self.run.items() if key != "attached"}
        self.assertEqual(
            first,
            {
                **expected,
                "uuid": first["uuid"],
                "created_at": first["created_at"],
                "helpful": None,
            },
        )
        url = f"{self.url}/{first['uuid']}"
        for value in (True, False, None):
            result = self.client.patch(url, {"helpful": value}, format="json")
            self.assertEqual(result.data["data"], first | {"helpful": value})
            listed = self.client.get(self.url)
            self.assertIn("no-store", listed["Cache-Control"])
            self.assertEqual(
                listed.data["data"]["items"], [second, first | {"helpful": value}]
            )
        self.assertEqual(self.client.delete(url).data["data"], {})
        self.assertFalse(TraceAssistantRun.objects.filter(uuid=first["uuid"]).exists())
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertEqual(self.client.get(self.url).data["data"]["items"], [second])

    def test_other_users_agents_sources_and_spaces_cannot_read_or_mutate_a_run(self):
        first = self.save()
        second_agent = self.new_agent(self.space)
        personal = Space.objects.create(name="Personal", type=1, creator=self.user)
        create_test_space_member(space=personal, user=self.user, role=1)
        other_agent = self.new_agent(personal)
        foreign_space = self.url.replace(self.space.uuid, personal.uuid)
        self.assertEqual(self.client.get(foreign_space).status_code, 404)
        self.client.force_authenticate(create_local_user("outsider"))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(
            self.client.post(self.url, self.run, format="json").status_code, 404
        )
        for user, url in (
            (self.admin, self.url),
            (self.user, self.url.replace(self.agent.uuid, second_agent.uuid)),
            (self.user, self.url.replace("signoz", "langfuse")),
            (self.user, foreign_space.replace(self.agent.uuid, other_agent.uuid)),
        ):
            with self.subTest(user=user, url=url):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(url).data["data"]["items"], [])
                self.save(url, question="Other turn")
                detail = f"{url}/{first['uuid']}"
                denied = self.client.patch(detail, {"helpful": True}, format="json")
                self.assertEqual(denied.status_code, 404)
                self.assertEqual(self.client.delete(detail).status_code, 404)
        self.assertEqual(self.client.get(self.url).data["data"]["items"], [first])

    def test_permission_and_route_are_rechecked_for_each_request(self):
        first = self.save()
        detail = f"{self.url}/{first['uuid']}"
        with patch.dict(
            ROLE_PERMISSIONS, {3: ROLE_PERMISSIONS[3] - {TELEMETRY_TRACE_READ}}
        ):
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(
                self.client.post(self.url, self.run, format="json").status_code, 403
            )
            self.assertEqual(self.client.delete(detail).status_code, 403)
        self.assertEqual(
            self.client.get(self.url.replace("signoz", "other")).status_code, 404
        )
        source = DataSource.objects.get(agent_type=self.kind, source_system="signoz")
        for obj, field, disabled in (
            (source, "enabled", 0),
            (source, "gmt_deleted", timezone.now()),
            (self.kind, "status", 0),
            (self.agent, "gmt_deleted", timezone.now()),
            (self.member, "gmt_deleted", timezone.now()),
            (self.space, "status", 0),
        ):
            with self.subTest(model=type(obj).__name__, field=field):
                record = type(obj).objects.filter(pk=obj.pk)
                record.update(**{field: disabled})
                self.assertEqual(self.client.get(self.url).status_code, 404)
                self.assertEqual(self.client.delete(detail).status_code, 404)
                record.update(**{field: getattr(obj, field)})
        self.assertEqual(self.client.get(self.url).data["data"]["items"], [first])

    def test_only_the_browser_session_can_write_with_csrf(self):
        cache.clear()
        browser = APIClient(enforce_csrf_checks=True)
        self.assertEqual(browser.get(self.url).status_code, 401)
        bearer = {"HTTP_AUTHORIZATION": "Bearer sk-aiv-fake"}
        self.assertEqual(browser.get(self.url, **bearer).status_code, 401)
        password = "Fixture-password-123!"
        self.user.set_password(password)
        self.user.save(update_fields=["password"])
        browser.get("/api/v1/auth/csrf")
        login = browser.post(
            "/api/v1/auth/login",
            {"email": self.user.email, "password": password},
            format="json",
            HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value,
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(
            browser.post(self.url, self.run, format="json").status_code, 403
        )
        csrf = {"HTTP_X_CSRFTOKEN": browser.cookies["csrftoken"].value}
        saved = browser.post(self.url, self.run, format="json", **csrf)
        self.assertEqual(saved.status_code, 200, saved.data)
        detail = f"{self.url}/{saved.data['data']['uuid']}"
        feedback = {"helpful": True}
        self.assertEqual(
            browser.patch(detail, feedback, format="json").status_code, 403
        )
        self.assertEqual(browser.delete(detail).status_code, 403)
        self.assertEqual(
            browser.patch(detail, feedback, format="json", **csrf).status_code, 200
        )
        self.assertEqual(browser.delete(detail, **csrf).status_code, 200)

    def test_reject_excerpts_identifiers_credentials_and_unbounded_fields(self):
        for changes in (
            {"attached": True},
            {"attached": 0},
            {"attached": None},
            {"excerpts": {"input": "private"}},
            {"rows": []},
            {"history": []},
            {"user_id": self.admin.pk},
            {"trace_id": "t"},
            {"connection_uuid": "m"},
            {"question": "Lookup " + self.agent.uuid},
            {"answer": "Failed 1234567890abcdef1234567890abcdef"},
            {"answer": "Span 1234567890abcdef"},
            {"question": "trace_id=sample"},
            {"question": "Span ID：private"},
            {"question": "sk-aiv-abcd12345"},
            {"answer": "Authorization: Bearer demo-token"},
            {"answer": "apiKey=demo"},
            {"answer": "eyJtest.header.signature"},
            {"answer": "data:text/plain;base64,cHJpdmF0ZQ=="},
            {"question": " "},
            {"answer": ["text"]},
            {"scope": "all"},
            {"mode": "unknown"},
            {"state": "failed"},
            {"elapsed_ms": -1},
            {"elapsed_ms": 1.5},
            {"elapsed_ms": 2**31},
            {"citation_count": 5},
            {"citation_count": -1},
            {"citation_count": True},
            {"total_rows": 0},
            {"total_rows": 2**53},
            {"answer": "a" * 4001},
            {"question": "q" * 1001},
        ):
            with self.subTest(field=next(iter(changes))):
                response = self.client.post(self.url, self.run | changes, format="json")
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("private", str(response.data))
        for missing in self.run:
            data = self.run.copy()
            data.pop(missing)
            self.assertEqual(
                self.client.post(self.url, data, format="json").status_code, 422
            )
        self.assertFalse(TraceAssistantRun.objects.exists())
        saved = self.save(scope="traces", question="q" * 1000, answer="a" * 4000)
        detail = f"{self.url}/{saved['uuid']}"
        for invalid in (
            {},
            {"helpful": 1},
            {"helpful": "true"},
            {"helpful": False, "answer": "edit"},
        ):
            self.assertEqual(
                self.client.patch(detail, invalid, format="json").status_code, 422
            )
        self.assertEqual(self.client.get(self.url).data["data"]["items"], [saved])

    def test_full_collection_retains_all_existing_answers(self):
        saved = [self.save(question=f"Question {i}") for i in range(40)]
        full = self.client.post(self.url, self.run, format="json")
        self.assertEqual(full.status_code, 409)
        self.assertEqual(full.data["code"], 4090)
        self.assertEqual(
            full.data["data"],
            {"error_key": "TRACE_ASSISTANT_LIMIT_REACHED", "limit": 40},
        )
        self.assertEqual(self.client.get(self.url).data["data"]["items"], saved[::-1])
        self.save(self.url.replace("signoz", "langfuse"))
        self.client.delete(f"{self.url}/{saved[0]['uuid']}")
        latest = self.save()
        self.assertEqual(
            self.client.get(self.url).data["data"]["items"], [latest, *saved[:0:-1]]
        )
