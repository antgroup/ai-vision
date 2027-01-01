"""Exercise the public node model settings without executing any jobs."""

from uuid import uuid4

from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, Space
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)


class InsightNodeModelsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_local_user("node-owner")
        cls.space = Space.objects.create(name="Space", type=1, creator=cls.user)
        create_test_space_member(space=cls.space, user=cls.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        cls.agent = create_test_agent(
            space=cls.space, agent_type=kind, agent_product="sdk", name="sdk"
        )
        cls.path = f"/api/v1/spaces/{cls.space.uuid}/insights"
        cls.query = f"?agent_uuid={cls.agent.uuid}"
        cls.body = {
            "question": "Which patterns repeat?",
            "model_connection_uuid": "default-model",
            "days": 7,
            "sample_size": 20,
            "interval_minutes": None,
            "errors_only": False,
        }

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def create(self, **changes):
        response = self.client.post(
            self.path + self.query, self.body | changes, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["data"]
        self.assertEqual(
            result.get("node_model_connections"),
            changes.get("node_model_connections", {}),
        )
        return result["uuid"]

    def test_omitted_or_empty_config_keeps_the_required_default(self):
        for changes in ({}, {"node_model_connections": {}}):
            with self.subTest(changes=changes):
                job = Insight.objects.get(uuid=self.create(**changes))
                self.assertEqual(job.node_model_connections, {})
                self.assertEqual(job.connection_for("discover"), "default-model")
        body = dict(self.body, node_model_connections={"discover": "other"})
        del body["model_connection_uuid"]
        response = self.client.post(self.path + self.query, body, format="json")
        self.assertEqual(response.status_code, 400)

    def test_sparse_overrides_round_trip_in_list_and_detail(self):
        nodes = {"assess": uuid4().hex, "plan": str(uuid4()), "review": "review_model"}
        uuid = self.create(
            direction="negative", investigate=True, node_model_connections=nodes
        )
        job = Insight.objects.get(uuid=uuid)
        self.assertEqual(job.node_model_connections, nodes)
        for node in ("discover", "classify", *nodes):
            self.assertEqual(job.connection_for(node), nodes.get(node, "default-model"))
        listing = self.client.get(self.path + self.query).json()["data"]["items"]
        detail = self.client.get(f"{self.path}/{uuid}{self.query}").json()["data"]
        for view in (listing[0], detail):
            self.assertEqual(view["node_model_connections"], nodes)
            self.assertEqual(view["model_connection_uuid"], "default-model")
            self.assertEqual(view["state"], "queued")

    def test_usage_and_directional_jobs_allow_only_reachable_nodes(self):
        grouping = {"discover": "discovery-v1", "classify": "assignment_v2"}
        self.create(node_model_connections=grouping)
        self.create(
            direction="positive", node_model_connections=grouping | {"assess": "judge"}
        )
        for direction, node in (
            ("usage", "assess"),
            ("usage", "plan"),
            ("usage", "review"),
            ("positive", "plan"),
            ("negative", "review"),
        ):
            with self.subTest(direction=direction, node=node):
                response = self.client.post(
                    self.path + self.query,
                    dict(
                        self.body,
                        direction=direction,
                        node_model_connections={node: "unused"},
                    ),
                    format="json",
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Insight.objects.count(), 2)

    def test_bad_or_sensitive_configuration_is_rejected_without_echo_or_storage(self):
        for value in (
            None,
            "",
            [],
            False,
            1,
            {"api_key": "sensitive"},
            {"unknown": "model"},
            {"Discover": "model"},
            {"discover": "model", "api_key": "sensitive"},
            *(
                {"discover": item}
                for item in (
                    None,
                    True,
                    1,
                    [],
                    {"api_key": "sensitive"},
                    "",
                    "../model",
                    "x" * 65,
                    "https://sensitive.test",
                    "Bearer sensitive",
                    "sk-proj-sensitive",
                )
            ),
        ):
            with self.subTest(value=value):
                response = self.client.post(
                    self.path + self.query,
                    dict(self.body, node_model_connections=value),
                    format="json",
                )
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(b"sensitive", response.content)
        self.assertFalse(Insight.objects.exists())

    def test_overrides_remain_private_to_owner_space_and_agent(self):
        nodes = {"discover": uuid4().hex}
        uuid = self.create(node_model_connections=nodes)
        detail = f"{self.path}/{uuid}"
        another = create_test_agent(
            space=self.space,
            agent_type=self.agent.agent_type,
            agent_product="sdk",
            name="other",
        )
        response = self.client.get(f"{detail}?agent_uuid={another.uuid}")
        self.assertEqual(response.status_code, 404)
        other_user = create_local_user("other")
        create_test_space_member(space=self.space, user=other_user, role=2)
        self.client.force_authenticate(user=other_user)
        response = self.client.get(detail + self.query)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(nodes["discover"], str(response.content))
