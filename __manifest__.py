# -*- coding: utf-8 -*-
{
    'name': 'Megaerp AI Provider',
    'version': '19.0.1.0',
    'license': 'LGPL-3',
    'summary': """This module adds support for Megaerp AI as a provider for LLM and embeddings.""",
    'author': 'Megaerp Team',
    'website': 'https://megaerp.co',
    'category': 'Hidden',
    'depends': ['mail', 'ai', 'ai_app', 'call_center'],
    'demo': [],
    'data': [
        'security/ir.model.access.csv',
        'views/res_config_settings_views.xml',
        'views/megaerp_ai_model_views.xml',
        'views/fusionpbx_settings_views.xml',
        'data/call_transfer_ai_tool.xml',
        'data/call_transfer_ai_topic.xml',
    ],

    'icon': '',
    'web_icon': '',

    'application': False,
    'installable': True,
    'auto_install': False,
    'post_init_hook': 'post_init_hook',
}
