# -*- coding: utf-8 -*-

from odoo import fields, models


class FusionPBXSettings(models.Model):
    _inherit = 'fusionpbx.settings'

    esl_transfer_context = fields.Char(
        string='Transfer Dialplan Context',
        default='default',
        help=(
            "FreeSWITCH dialplan context used by uuid_transfer. The resulting "
            "command is: uuid_transfer <uuid> <extension> XML <context>."
        ),
    )
