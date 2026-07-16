from odoo.addons.ai.utils.llm_api_service import LLMApiService
from odoo.addons.ai.utils import llm_providers
from odoo.addons.ai.models import ai_agent
from logging import getLogger
import requests
import json

_logger = getLogger(__name__)


if not hasattr(llm_providers, "_mega_original_get_provider"):
    llm_providers._mega_original_get_provider = llm_providers.get_provider
if not hasattr(ai_agent.AIAgent, "_mega_original_get_llm_model_selection"):
    ai_agent.AIAgent._mega_original_get_llm_model_selection = ai_agent.AIAgent._get_llm_model_selection
if not hasattr(ai_agent.AIAgent, "_mega_original_get_provider"):
    ai_agent.AIAgent._mega_original_get_provider = ai_agent.AIAgent._get_provider
if not hasattr(ai_agent.AIAgent, "_mega_original_get_embedding_model"):
    ai_agent.AIAgent._mega_original_get_embedding_model = ai_agent.AIAgent._get_embedding_model

_original_get_provider = llm_providers._mega_original_get_provider
_original_ai_agent_get_llm_model_selection = ai_agent.AIAgent._mega_original_get_llm_model_selection
_original_ai_agent_get_provider = ai_agent.AIAgent._mega_original_get_provider
_original_ai_agent_get_embedding_model = ai_agent.AIAgent._mega_original_get_embedding_model


# Every provider except ``google`` is exposed by the MegaERP proxy through its
# OpenAI-compatible chat-completions endpoint.  Keep this decision in one place
# so request routing and tool-result formatting cannot get out of sync again.
GOOGLE_NATIVE_PROVIDER = "google"


def _get_synced_model(env, llm_model):
    if not llm_model or "megaerp.ai.model" not in env:
        return False
    Model = env["megaerp.ai.model"].sudo()
    try:
        if not Model._table_exists():
            return False
        return Model.search([("name", "=", llm_model), ("active", "=", True)], limit=1)
    except Exception:
        _logger.exception("Could not lookup synced AI model %s", llm_model)
        return False


def _mega_get_provider(env, llm_model):
    model = _get_synced_model(env, llm_model)
    if model:
        return model.provider
    return _original_get_provider(env, llm_model)


def _get_provider_model(env, llm_model):
    model = _get_synced_model(env, llm_model)
    if model:
        return model.provider_model or model.name
    return llm_model


def _is_payload_logging_enabled(env):
    value = env["ir.config_parameter"].sudo().get_param("megaerp_ai_provider.log_llm_payload")
    return str(value).lower() in ("1", "true", "yes", "on")


def _mega_ai_agent_get_llm_model_selection(self):
    Model = self.env["megaerp.ai.model"].sudo()
    try:
        if Model._table_exists():
            records = Model.search([("active", "=", True)])
            return [(record.name, record.model_label or record.name) for record in records]
    except Exception:
        _logger.exception("Could not build synced AI model selection.")
    return _original_ai_agent_get_llm_model_selection(self)


def _mega_ai_agent_get_provider(self):
    self.ensure_one()
    model = _get_synced_model(self.env, self.llm_model)
    if model:
        return model.provider
    return _original_ai_agent_get_provider(self)


def _mega_ai_agent_get_embedding_model(self):
    self.ensure_one()
    model = _get_synced_model(self.env, self.llm_model)
    if model:
        return "text-embedding-3-small"
    return _original_ai_agent_get_embedding_model(self)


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
    _logger.debug("API Endpoint: %s (timeout: %ss)", f"{self.base_url}/chat/completions", request_timeout)
    if _is_payload_logging_enabled(self.env):
        _logger.debug(
            "MegaERP AI request payload:\n%s",
            json.dumps(body, ensure_ascii=False, indent=2, default=str),
        )

    try:
        res = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json=body,
            timeout=request_timeout,
        )
        res.raise_for_status()
        data = res.json()

        _logger.debug("API Response Status: %s", res.status_code)

        if "choices" not in data or not data["choices"]:
            raise ValueError("No choices in response")

        choice = data["choices"][0]
        msg = choice.get("message", {})

        tool_calls = msg.get("tool_calls")
        if tool_calls:
            clean_tool_calls = []
            for call in tool_calls:
                fn = call.get("function") or {}
                # Some OpenAI-compatible gateways omit the call id.  Falling
                # back to the function name matches Gemini's older behavior.
                call_id = call.get("id") or fn.get("name")
                clean_call = {
                    "id": call_id,
                    "type": call.get("type", "function"),
                    "function": fn,
                }
                if "index" in call:
                    clean_call["index"] = call["index"]
                if "extra_content" in call:
                    # Gemini 3 puts its mandatory thought signature here.  It
                    # must be replayed verbatim on the next request.
                    clean_call["extra_content"] = call["extra_content"]
                clean_tool_calls.append(clean_call)

            next_inputs.append({
                "role": "assistant",
                "content": msg.get("content"),
                "tool_calls": clean_tool_calls,
            })

            for call in tool_calls:
                fn = call.get("function", {})
                call_id = call.get("id") or fn.get("name")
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
                    _logger.debug("Normalized selected_groupbys: %s", args["selected_groupbys"])

                self._remember_tool_call(call_id, fn.get("name"))
                to_call.append((fn.get("name"), call_id, args))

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


def _remember_tool_call(self, tool_call_id, tool_name):
    """Remember a tool name because Odoo's execution loop only returns its id."""
    if tool_call_id and tool_name:
        if not hasattr(self, "_mega_tool_call_names"):
            self._mega_tool_call_names = {}
        self._mega_tool_call_names[tool_call_id] = tool_name


def _serialize_tool_result(return_value):
    """Return valid JSON for structured results and preserve plain strings."""
    if isinstance(return_value, str):
        return return_value
    try:
        return json.dumps(return_value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(return_value)


def _build_tool_call_response(self, tool_call_id, return_value):
    """Build tool call response for different providers."""
    tool_name = getattr(self, "_mega_tool_call_names", {}).get(tool_call_id)
    serialized_result = _serialize_tool_result(return_value)

    if self.provider != GOOGLE_NATIVE_PROVIDER:
        response = {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": serialized_result,
        }
        # Gemini and Vertex require the function name alongside the call id.
        # Do not add this extension for providers with stricter OpenAI schemas.
        if tool_name and self.provider in ("gemini", "vertex_ai"):
            response["name"] = tool_name
        return response

    function_response = {
        "name": tool_name or tool_call_id,
        "response": {"result": serialized_result},
    }
    if tool_name and tool_call_id != tool_name:
        function_response["id"] = tool_call_id
    return {
        "role": "user",
        "parts": [{"functionResponse": function_response}],
    }


def _request_llm(self, *args, **kwargs):
    """Route request to appropriate LLM handler based on provider."""
    requested_model = args[0] if args else kwargs.get("llm_model")
    if args:
        resolved_model = _get_provider_model(self.env, args[0])
        args = (resolved_model, *args[1:])
    elif kwargs.get("llm_model"):
        resolved_model = _get_provider_model(self.env, kwargs["llm_model"])
        kwargs["llm_model"] = resolved_model
    else:
        resolved_model = requested_model

    _logger.debug(
        "MegaERP AI model mapping: provider=%s odoo_model=%s provider_model=%s",
        self.provider,
        requested_model,
        resolved_model,
    )

    if self.provider == GOOGLE_NATIVE_PROVIDER:
        return self._request_llm_google(*args, **kwargs)
    return self._request_llm_grok(*args, **kwargs)


def _get_api_token(self):
    """Get AI API token from system parameters."""
    token = self.env['ir.config_parameter'].sudo().get_param('ai.mega_token')
    if token:
        return token
    raise ValueError("AI token not configured.")


# Patch LLMApiService with new methods
llm_providers.get_provider = _mega_get_provider
ai_agent.get_provider = _mega_get_provider
ai_agent.AIAgent._get_llm_model_selection = _mega_ai_agent_get_llm_model_selection
ai_agent.AIAgent._get_provider = _mega_ai_agent_get_provider
ai_agent.AIAgent._get_embedding_model = _mega_ai_agent_get_embedding_model
LLMApiService._request_llm_grok = _request_llm_grok
LLMApiService._remember_tool_call = _remember_tool_call
LLMApiService._build_tool_call_response = _build_tool_call_response
LLMApiService._request_llm = _request_llm
LLMApiService._get_api_token = _get_api_token


_logger.debug("MegaERP AI provider request handlers registered")
