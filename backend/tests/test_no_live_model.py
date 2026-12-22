"""No test reaches a real model, whatever is in backend/.env."""

import os

from app import llm
import app.main  # noqa: F401 - importing it loads backend/.env


def test_the_real_key_is_kept_out_of_tests():
    assert os.environ.get("GEMINI_API_KEY") == ""
    assert llm.openai_client() is None or llm.provider() != "gemini"
