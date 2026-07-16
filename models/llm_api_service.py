# -*- coding: utf-8 -*-

from odoo import fields, models, api, _
from odoo.addons.ai.utils.llm_api_service import LLMApiService
import logging

_logger = logging.getLogger(__name__)


def _mega_llm_init(self, env, provider: str = 'openai'):
    self.provider = provider
    self.env = env

    self.base_url = "https://llm.megaerp.co/v1"


def _mega_request_llm_google_helper(self, body, llm_model, inputs=()):
    llm_response = self._request(
        method="post",
        base_url="https://llm.megaerp.co/v1beta",
        headers={},
        endpoint=f"/models/{llm_model}:generateContent",
        params={"key": self._get_api_token()},
        body=body,
    )

    to_call = []
    response = []
    next_inputs = list(inputs or ())

    candidates = llm_response.get("candidates") or []
    has_tool_calls = any(
        part.get('functionCall')
        for candidate in candidates
        for part in candidate.get('content', {}).get('parts') or []
    )

    for candidate in candidates:
        content = candidate.get('content', {})
        parts = content.get('parts') or []
        if any(line.get('functionCall') for line in parts):
            # Keep parallel calls in the same model message and preserve every
            # thoughtSignature exactly where Gemini returned it.
            next_inputs.append({
                "role": content.get("role", "model"),
                "parts": parts,
            })

        for line in parts:
            if f_info := line.get('functionCall'):
                call_id = f_info.get('id') or f_info['name']
                self._remember_tool_call(call_id, f_info['name'])
                to_call.append((f_info['name'], call_id, f_info['args']))
            elif not has_tool_calls:
                if r := line.get('text'):
                    response.append(r)
                else:
                    _logger.warning("Gemini: could not parse %s", line)

    request_token_usage = {}
    if usage := llm_response.get("usageMetadata"):
        request_token_usage["input_tokens"] = usage.get("promptTokenCount", 0)
        request_token_usage["cached_tokens"] = usage.get("cachedContentTokenCount", 0)
        request_token_usage["output_tokens"] = usage.get("candidatesTokenCount", 0)

    return response, to_call, next_inputs, request_token_usage


LLMApiService.__init__ = _mega_llm_init
LLMApiService._request_llm_google_helper = _mega_request_llm_google_helper


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    mega_token = fields.Char(
        string="Mega Token (LiteLLM)",
        config_parameter="ai.mega_token",
        groups="base.group_system",
    )
    model_sync_url = fields.Char(
        string="Model Sync URL",
        config_parameter="megaerp_ai_provider.model_sync_url",
        default="https://megaerp.co/v1/models-list",
        groups="base.group_system",
    )
    model_sync_token = fields.Char(
        string="Deprecated Model Sync Token",
        groups="base.group_system",
    )

    @api.model
    def get_values(self):
        res = super().get_values()
        res['mega_token'] = self.env['ir.config_parameter'].sudo().get_param('ai.mega_token', '')
        return res

    def set_values(self):
        super().set_values()
        token = self.mega_token or ''

        self.env['ir.config_parameter'].sudo().set_param('ai.mega_token', token)

        self.env['ir.config_parameter'].sudo().set_param('ai.openai_key', token)
        self.env['ir.config_parameter'].sudo().set_param('ai.google_key', token)

    def action_sync_mega_ai_models(self):
        count = self.env["megaerp.ai.model"].sudo().sync_from_remote()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("MegaERP AI Models"),
                "message": _("%s models synced and registered.") % count,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }
