from odoo.addons.ai.utils.llm_api_service import LLMApiService
from odoo.addons.ai.utils import llm_providers
from logging import getLogger
import requests
import json

_logger = getLogger(__name__)


def _request_llm_grok(self, llm_model, system_prompts, user_prompts, tools=None,
                      files=None, schema=None, temperature=0.2, inputs=(), web_grounding=False):
    """
    Request handler for Grok/OpenAI-compatible API endpoints.
    Handles requests to Grok, GPT, and Gemini models via OpenAI-compatible API.
    """
    messages = [
        *[{"role": "system", "content": p} for p in (system_prompts or [])],
        *[{"role": "user", "content": p} for p in (user_prompts or [])],
        *inputs,
    ]

    body = {
        "model": llm_model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }

    if tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t,
                    "description": d[0],
                    "parameters": d[3]
                }
            }
            for t, d in tools.items()
        ]

    to_call = []
    next_inputs = list(inputs or [])

    THINKING_MODELS = ("gemini-3", "gemini-2.5", "grok-4", "grok-3")
    is_thinking_model = any(llm_model.startswith(m) for m in THINKING_MODELS)
    request_timeout = 120 if is_thinking_model else 30

    headers = {"Authorization": f"Bearer {self._get_api_token()}"}
    _logger.info("API Endpoint: %s (timeout: %ss)", f"{self.base_url}/chat/completions", request_timeout)

    try:
        res = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json=body,
            timeout=request_timeout,
        )
        res.raise_for_status()
        data = res.json()

        _logger.info("API Response Status: %s", res.status_code)

        if "choices" not in data or not data["choices"]:
            raise ValueError("No choices in response")

        choice = data["choices"][0]
        msg = choice.get("message", {})

        tool_calls = msg.get("tool_calls")
        if tool_calls:
            clean_tool_calls = []
            for call in tool_calls:
                clean_call = {
                    "id": call.get("id"),
                    "type": call.get("type", "function"),
                    "function": call.get("function", {}),
                    "index": call.get("index"),
                }
                clean_tool_calls.append(clean_call)

            next_inputs.append({
                "role": "assistant",
                "content": None,
                "tool_calls": clean_tool_calls,
            })

            for call in tool_calls:
                fn = call.get("function", {})
                args = json.loads(fn.get("arguments") or "{}")

                if "selected_groupbys" in args:
                    GROUPBY_ALIASES = {
                        "group_by_date": "date",
                        "group_by_salesperson": "user_id",
                        "group_by_customer": "partner_id",
                        "group_by_product": "product_id",
                        "group_by_category": "categ_id",
                        "group_by_company": "company_id",
                        "group_by_team": "team_id",
                        "group_by_country": "country_id",
                        "order_date": "date",
                        "sale_date": "date",
                        "salesperson": "user_id",
                        "customer": "partner_id",
                        "product": "product_id",
                    }
                    normalized = []
                    for gb in args["selected_groupbys"]:
                        base = gb.split(":")[0] if ":" in gb else gb
                        base = GROUPBY_ALIASES.get(base, base)
                        normalized.append(base)
                    args["selected_groupbys"] = normalized
                    fn["arguments"] = json.dumps(args)
                    _logger.info("Normalized selected_groupbys: %s", args["selected_groupbys"])

                to_call.append((fn.get("name"), call.get("id"), args))

            return [], to_call, next_inputs

        content = msg.get("content") or ""
        responses = [content]
        next_inputs.append({"role": "assistant", "content": content})
        return responses, [], next_inputs

    except requests.exceptions.Timeout:
        _logger.error("API request timed out after %ss for model: %s", request_timeout, llm_model)
        return ["متأسفانه پاسخ مدل خیلی طول کشید. لطفاً دوباره تلاش کنید."], [], next_inputs
    except requests.exceptions.RequestException as e:
        error_text = ""
        if 'res' in locals():
            error_text = res.text
            _logger.error("API Error Response: %s", error_text)
        _logger.error("API request failed: %s", e)
        if "429" in str(e) or "rate" in error_text.lower() or "too many" in error_text.lower():
            return ["محدودیت درخواست به سرویس هوش مصنوعی رسیده است. لطفاً چند لحظه صبر کنید و دوباره تلاش کنید."], [], next_inputs
        return ["متأسفانه خطایی در ارتباط با سرویس هوش مصنوعی رخ داد. لطفاً دوباره تلاش کنید."], [], next_inputs
    except (KeyError, ValueError, json.JSONDecodeError) as e:
        _logger.error("Response parsing failed: %s", e)
        return ["متأسفانه خطایی در پردازش پاسخ رخ داد. لطفاً دوباره تلاش کنید."], [], next_inputs


def _build_tool_call_response(self, tool_call_id, return_value):
    """Build tool call response for different providers."""
    if self.provider in ("openai", "grok", "gpt-oss", "gpt", "gemini"):
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": str(return_value),
        }

    if self.provider == "google":
        return {
            "role": "user",
            "parts": [{
                "functionResponse": {
                    "name": tool_call_id,
                    "response": {"result": str(return_value)},
                },
            }],
        }

    raise NotImplementedError(f"Unsupported provider: {self.provider}")


def _request_llm(self, *args, **kwargs):
    """Route request to appropriate LLM handler based on provider."""
    if self.provider in ("openai", "gpt-oss", "gpt", "grok", "gemini"):
        return self._request_llm_grok(*args, **kwargs)
    elif self.provider == "google":
        return self._request_llm_google(*args, **kwargs)
    else:
        raise NotImplementedError(f"Unsupported provider {self.provider}")


def _get_api_token(self):
    """Get AI API token from system parameters."""
    token = self.env['ir.config_parameter'].sudo().get_param('ai.mega_token')
    if token:
        return token
    raise ValueError("AI token not configured.")


# Patch LLMApiService with new methods
LLMApiService._request_llm_grok = _request_llm_grok
LLMApiService._build_tool_call_response = _build_tool_call_response
LLMApiService._request_llm = _request_llm
LLMApiService._get_api_token = _get_api_token


# ============================================================================
# PROVIDERS CONFIGURATION
# ============================================================================

# GPT-OSS Provider (Chat 1)
gpt_oss_provider = llm_providers.Provider(
    name="gpt-oss",
    display_name="Chat 1",
    embedding_model="openai/gpt-oss-20b",
    embedding_config={},
    llms=[
        ("openai/gpt-oss-20b", "Chat 1"),
    ],
)

# GPT Provider (OpenAI Models)
gpt_provider = llm_providers.Provider(
    name="gpt",
    display_name="GPT (OpenAI)",
    embedding_model="text-embedding-3-small",
    embedding_config={},
    llms=[
        ("gpt-3.5-turbo", "GPT-3.5 Turbo"),
        ("gpt-4", "GPT-4"),
        ("gpt-4.1", "GPT-4.1"),
        ("gpt-4o", "GPT-4o"),
        ("gpt-4.1-mini", "GPT-4.1 Mini"),
        ("gpt-5", "GPT-5"),
        ("gpt-5-mini", "GPT-5 Mini"),
    ],
)

# Gemini Provider (Google Gemini Models)
gemini_provider = llm_providers.Provider(
    name="gemini",
    display_name="Gemini (Google)",
    embedding_model="text-embedding-3-small",
    embedding_config={},
    llms=[
        ("gemini-2.5-flash", "Gemini 2.5 Flash"),
        ("gemini-2.5-pro", "Gemini 2.5 Pro"),
        ("gemini-3-pro-preview", "Gemini 3 Pro Preview"),
        ("gemini-3-flash-preview", "Gemini 3 Flash Preview"),
    ],
)

# Grok Provider (xAI Models)
grok_provider = llm_providers.Provider(
    name="grok",
    display_name="Grok (xAI)",
    embedding_model="text-embedding-3-small",
    embedding_config={},
    llms=[
        ("grok-3", "Grok 3"),
        ("grok-3-mini", "Grok 3 Mini"),
        ("grok-4", "Grok 4"),
        ("grok-4-latest", "Grok 4 Latest"),
        ("grok-4-1", "Grok 4.1"),
        ("grok-4-1-fast", "Grok 4.1 Fast"),
        ("grok-4-1-fast-non-reasoning", "Grok 4.1 Fast (Non-Reasoning)"),
    ],
)


# ============================================================================
# REGISTER PROVIDERS
# ============================================================================

if not any(p.name == "gpt-oss" for p in llm_providers.PROVIDERS):
    llm_providers.PROVIDERS.append(gpt_oss_provider)
    llm_providers.EMBEDDING_MODELS_SELECTION.append(
        (gpt_oss_provider.embedding_model, gpt_oss_provider.display_name)
    )
    _logger.info("✅ GPT-OSS (Chat 1) provider registered")

if not any(p.name == "gpt" for p in llm_providers.PROVIDERS):
    llm_providers.PROVIDERS.append(gpt_provider)
    llm_providers.EMBEDDING_MODELS_SELECTION.append(
        (gpt_provider.embedding_model, gpt_provider.display_name)
    )
    _logger.info("✅ GPT (OpenAI) provider registered with 7 models")

if not any(p.name == "gemini" for p in llm_providers.PROVIDERS):
    llm_providers.PROVIDERS.append(gemini_provider)
    llm_providers.EMBEDDING_MODELS_SELECTION.append(
        (gemini_provider.embedding_model, gemini_provider.display_name)
    )
    _logger.info("✅ Gemini (Google) provider registered with 4 models")

if not any(p.name == "grok" for p in llm_providers.PROVIDERS):
    llm_providers.PROVIDERS.append(grok_provider)
    llm_providers.EMBEDDING_MODELS_SELECTION.append(
        (grok_provider.embedding_model, grok_provider.display_name)
    )
    _logger.info("✅ Grok (xAI) provider registered with 7 models")

_logger.info("=" * 60)
_logger.info("🚀 AI Providers Registration Summary:")
_logger.info("   ✅ Chat 1 (GPT-OSS): 1 model")
_logger.info("   ✅ GPT (OpenAI): 7 models")
_logger.info("   ✅ Gemini (Google): 4 models")
_logger.info("   ✅ Grok (xAI): 7 models")
_logger.info("   Total: 19 models registered")
_logger.info("=" * 60)