# -*- coding: utf-8 -*-
from . import models


def post_init_hook(env):
    env["megaerp.ai.model"].sudo()._seed_defaults()
