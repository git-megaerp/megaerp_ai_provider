from unittest import TestCase
from unittest.mock import Mock, patch

from odoo.addons.ai.utils.llm_api_service import LLMApiService

from ..models import llm_providers as provider_module


class _ConfigParameters:
    def sudo(self):
        return self

    def get_param(self, key, default=None):
        return default


class _Environment:
    def __contains__(self, model_name):
        return model_name == "ir.config_parameter"

    def __getitem__(self, model_name):
        if model_name == "ir.config_parameter":
            return _ConfigParameters()
        raise KeyError(model_name)


class TestLLMProviders(TestCase):
    def _service(self, provider):
        service = object.__new__(LLMApiService)
        service.provider = provider
        service.env = _Environment()
        service.base_url = "https://llm.example/v1"
        service._get_api_token = lambda: "token"
        return service

    def test_vertex_ai_tool_result_uses_chat_completions_format(self):
        service = self._service("vertex_ai")
        service._remember_tool_call("call-1", "create_record")

        self.assertEqual(service._build_tool_call_response("call-1", {"id": 42}), {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "create_record",
            "content": '{"id": 42}',
        })

    def test_gemini_thought_signature_is_replayed(self):
        service = self._service("gemini")
        thought_signature = "encrypted-signature"
        api_response = Mock()
        api_response.status_code = 200
        api_response.raise_for_status.return_value = None
        api_response.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "create_record",
                            "arguments": '{"name": "Test"}',
                        },
                        "extra_content": {
                            "google": {"thought_signature": thought_signature},
                        },
                    }],
                },
            }],
        }

        with patch.object(provider_module.requests, "post", return_value=api_response):
            responses, actions, inputs = service._request_llm_grok(
                "gemini-3-flash-preview", [], ["Create a record"],
            )

        self.assertEqual(responses, [])
        self.assertEqual(actions, [("create_record", "call-1", {"name": "Test"})])
        self.assertEqual(
            inputs[0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"],
            thought_signature,
        )

    def test_google_native_parallel_calls_stay_in_one_model_message(self):
        service = self._service("google")
        service._request = lambda **kwargs: {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "functionCall": {
                                "id": "call-1",
                                "name": "first_tool",
                                "args": {"value": 1},
                            },
                            "thoughtSignature": "signature",
                        },
                        {
                            "functionCall": {
                                "id": "call-2",
                                "name": "second_tool",
                                "args": {"value": 2},
                            },
                        },
                    ],
                },
            }],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 5,
            },
        }

        responses, actions, inputs, usage = service._request_llm_google_helper(
            {}, "gemini-3-flash-preview",
        )

        self.assertEqual(responses, [])
        self.assertEqual(len(actions), 2)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(len(inputs[0]["parts"]), 2)
        self.assertEqual(inputs[0]["parts"][0]["thoughtSignature"], "signature")
        self.assertEqual(usage["input_tokens"], 10)
        self.assertEqual(usage["output_tokens"], 5)

        self.assertEqual(service._build_tool_call_response("call-1", "done"), {
            "role": "user",
            "parts": [{
                "functionResponse": {
                    "name": "first_tool",
                    "id": "call-1",
                    "response": {"result": "done"},
                },
            }],
        })
