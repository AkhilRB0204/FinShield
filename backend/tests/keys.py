"""API keys for the test session, set in the environment by ``conftest.py``
before the app reads them. Made up for tests; no deployment uses them."""

TEST_API_KEY = "test-full-key-not-a-real-secret"
TEST_DEMO_KEY = "test-demo-key-not-a-real-secret"

AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}
