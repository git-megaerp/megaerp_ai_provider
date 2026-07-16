# -*- coding: utf-8 -*-

from collections import defaultdict
import logging

import requests

from odoo import api, fields, models, _
from odoo.addons.ai.utils import llm_providers
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


MANAGED_PROVIDER_NAMES = {
    "openai", "google", "gpt-oss", "gpt", "gemini", "grok", "vertex_ai",
}
ALLOWED_MODULE_NAMES = {"ai", "ai_app"}


def _upsert_provider(provider_name, display_name, llms):
    existing = next((p for p in llm_providers.PROVIDERS if p.name == provider_name), None)
    embedding_model = "text-embedding-3-small"
    embedding_config = {}
    if existing:
        embedding_model = existing.embedding_model
        embedding_config = existing.embedding_config
        llm_providers.PROVIDERS.remove(existing)

    llm_providers.PROVIDERS.append(llm_providers.Provider(
        name=provider_name,
        display_name=display_name,
        embedding_model=embedding_model,
        embedding_config=embedding_config,
        llms=llms,
    ))

    if (embedding_model, display_name) not in llm_providers.EMBEDDING_MODELS_SELECTION:
        llm_providers.EMBEDDING_MODELS_SELECTION.append((embedding_model, display_name))


def register_models_in_ai_registry(records, replace_provider_names=None):
    grouped = defaultdict(list)
    labels = {}
    for record in records:
        provider = record["provider"]
        labels[provider] = record.get("provider_display_name") or provider
        grouped[provider].append((record["name"], record.get("model_label") or record["name"]))

    if replace_provider_names is not None:
        replace_provider_names = set(replace_provider_names)
        llm_providers.PROVIDERS[:] = [
            provider
            for provider in llm_providers.PROVIDERS
            if provider.name not in replace_provider_names
        ]

    for provider, llms in grouped.items():
        _upsert_provider(provider, labels[provider], llms)


class MegaerpAIModel(models.Model):
    _name = "megaerp.ai.model"
    _description = "MegaERP AI Model"
    _rec_name = "model_label"
    _order = "provider, sequence, model_label"

    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    provider = fields.Char(required=True, index=True)
    provider_display_name = fields.Char(required=True)
    name = fields.Char(string="Odoo Model", required=True, index=True)
    model_label = fields.Char(required=True)
    provider_model = fields.Char(string="Provider Model", required=True, index=True)
    synced_at = fields.Datetime(readonly=True, copy=False)
    sync_source = fields.Selection(
        [("seed", "Seed"), ("remote", "Remote"), ("manual", "Manual")],
        default="manual",
        required=True,
    )

    _uniq_model = models.Constraint(
        "UNIQUE(name)",
        "Odoo model name must be unique.",
    )

    def _register_hook(self):
        result = super()._register_hook()
        try:
            self._sync_registry_from_records()
        except Exception:
            _logger.exception("Could not register MegaERP AI models during registry init.")
        return result

    @api.model
    def _table_exists(self):
        self.env.cr.execute("SELECT to_regclass(%s)", [self._table])
        return bool(self.env.cr.fetchone()[0])

    @api.model
    def _seed_defaults(self):
        self._sync_registry_from_records(replace_provider_names=MANAGED_PROVIDER_NAMES)

    @api.model
    def _sync_registry_from_records(self, replace_provider_names=None):
        if not self._table_exists():
            return
        records = self.sudo().search([("active", "=", True)])
        if not records:
            if replace_provider_names:
                register_models_in_ai_registry([], replace_provider_names=replace_provider_names)
            return
        register_models_in_ai_registry([{
            "provider": record.provider,
            "provider_display_name": record.provider_display_name,
            "name": record.name,
            "model_label": record.model_label,
        } for record in records], replace_provider_names=replace_provider_names)

    @api.model
    def sync_from_remote(self):
        url = "https://megaerp.co/v1/models-list"
        headers = {"Accept": "application/json"}

        try:
            response = requests.post(url, json={"source": "megaerp_ai_provider"}, headers=headers, timeout=30)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as error:
            raise UserError(_("Could not sync AI models: %s") % error) from error
        except ValueError as error:
            raise UserError(_("Model sync endpoint did not return JSON.")) from error

        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            raise UserError(_("Model sync response must include a models list."))

        vals_list = []
        provider_names = set()
        seen_model_names = set()
        now = fields.Datetime.now()
        for index, item in enumerate(models, start=1):
            if not isinstance(item, dict):
                continue
            odoo_modules = item.get("odoo_modules") or []
            if not ALLOWED_MODULE_NAMES.intersection(odoo_modules):
                continue
            odoo_model = (item.get("odoo_model") or item.get("name") or "").strip()
            provider_model = (item.get("provider_model") or item.get("model") or odoo_model).strip()
            provider = (item.get("provider") or "").strip()
            if not odoo_model or not provider_model or not provider:
                continue
            if odoo_model in seen_model_names:
                continue
            seen_model_names.add(odoo_model)
            provider_names.add(provider)
            vals_list.append({
                "name": odoo_model,
                "sequence": index,
                "provider": provider,
                "provider_display_name": (item.get("provider_display_name") or provider).strip(),
                "model_label": (item.get("display_name") or item.get("model_label") or odoo_model).strip(),
                "provider_model": provider_model,
                "synced_at": now,
                "sync_source": "remote",
                "active": bool(item.get("active", True)),
            })

        Model = self.sudo()
        previous_provider_names = set(Model.search([]).mapped("provider")) | MANAGED_PROVIDER_NAMES
        Model.search([]).unlink()
        if vals_list:
            Model.create(vals_list)
            synced_model_names = [vals["name"] for vals in vals_list]
            self.env.cr.execute(
                """
                UPDATE ai_agent
                   SET llm_model = %s
                 WHERE llm_model IS NOT NULL
                   AND NOT (llm_model = ANY(%s))
                """,
                [synced_model_names[0], synced_model_names],
            )

        self._sync_registry_from_records(replace_provider_names=previous_provider_names | provider_names)
        return len(vals_list)
