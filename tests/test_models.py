import unittest

from pydantic import ValidationError

from app.models import ConnectionConfig, PublishRequest, SubscriptionRequest, TopicRequest


class TopicValidationTests(unittest.TestCase):
    def test_valid_filters_and_publication_topics(self):
        for topic in ("#", "sensor/+/temperature", "sensor/#", "/+"):
            self.assertEqual(SubscriptionRequest(topic=topic).topic, topic)
        self.assertEqual(PublishRequest(topic="sensor/value", payload="").topic, "sensor/value")

    def test_invalid_filters_and_publication_topics(self):
        for topic in ("sensor/#/temperature", "sensor/a+", "sensor/+", "a\x00b", "é" * 32768):
            with self.subTest(topic=topic[:30]):
                if topic == "sensor/+":
                    with self.assertRaises(ValidationError):
                        PublishRequest(topic=topic, payload="")
                else:
                    with self.assertRaises(ValidationError):
                        TopicRequest(topic=topic)
        with self.assertRaises(ValidationError):
            PublishRequest(topic="sensor/#", payload="")

    def test_blank_or_nul_connection_values_are_rejected(self):
        for host, client_id in (("  ", "test"), ("localhost", "bad\x00id"), (" host", "test")):
            with self.subTest(host=host, client_id=client_id), self.assertRaises(ValidationError):
                ConnectionConfig(host=host, client_id=client_id)

    def test_protocol_defaults_to_311_and_accepts_only_supported_versions(self):
        self.assertEqual(ConnectionConfig(host="localhost", client_id="test").protocol_version, "3.1.1")
        self.assertEqual(ConnectionConfig(host="localhost", client_id="test", protocol_version="5.0").protocol_version, "5.0")
        with self.assertRaises(ValidationError):
            ConnectionConfig(host="localhost", client_id="test", protocol_version="4.0")


if __name__ == "__main__":
    unittest.main()
