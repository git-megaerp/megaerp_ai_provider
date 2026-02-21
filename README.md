# Megaerp AI Provider

An Odoo 19 module that connects the built-in AI assistant to a self-hosted proxy, giving you access to multiple LLM providers through a single API endpoint.

---

## Features

- Routes all AI requests through `llm.megaerp.co` (OpenAI-compatible)
- Supports **19 models** across 4 providers out of the box
- Automatically handles tool calls, groupby normalization, and provider-specific quirks
- Configurable API token via Odoo Settings UI

## Supported Providers & Models

| Provider | Models |
|----------|--------|
| **Chat 1** (GPT-OSS) | `openai/gpt-oss-20b` |
| **GPT** (OpenAI) | `gpt-3.5-turbo`, `gpt-4`, `gpt-4.1`, `gpt-4o`, `gpt-4.1-mini`, `gpt-5`, `gpt-5-mini` |
| **Gemini** (Google) | `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-3-pro-preview`, `gemini-3-flash-preview` |
| **Grok** (xAI) | `grok-3`, `grok-3-mini`, `grok-4`, `grok-4-latest`, `grok-4-1`, `grok-4-1-fast`, `grok-4-1-fast-non-reasoning` |

## Installation

1. Copy the module folder into your Odoo addons path.
2. Restart the Odoo server.
3. Go to **Apps**, search for `Megaerp AI Provider`, and install it.
4. Navigate to **Settings → Technical → AI** and enter your Megaerp API token in the **Mega Token** field.

## Requirements

- Odoo 19
- `ai` and `ai_app` modules installed
- Megaerp token from https://megaerp.co/my/ai

## Configuration

| Setting | Key | Description |
|---------|-----|-------------|
| Mega Token | `ai.mega_token` | Bearer token for the proxy |

The token is automatically synced to `ai.openai_key` and `ai.google_key` so native Odoo AI features continue to work.

## Module Structure

```
mega_ai_provider/
├── models/
│   ├── llm_api_service.py   # Patches LLMApiService: __init__, Google helper
│   └── llm_providers.py     # Registers providers, handles OpenAI-compatible requests
├── views/
│   └── res_config_settings_views.xml
└── __manifest__.py
```