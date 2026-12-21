"""Local template with real login and an independently built frontend."""

import os
import sys
from pathlib import Path

from bk_plugin.patch.plugin import *  # noqa: F403

project = Path.cwd()
ALLOWED_HOSTS = [os.environ["RECO_HOST"], "127.0.0.1", "localhost"]
DEBUG = False
ROOT_URLCONF = "recommend_local_urls"
SESSION_COOKIE_DOMAIN = CSRF_COOKIE_DOMAIN = None
STATICFILES_DIRS = [str(Path(__file__).resolve().parent / "dist/static")]
TEMPLATES[0]["DIRS"] = (str(project / ".venv/reco-templates"), *TEMPLATES[0]["DIRS"])  # noqa: F405
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(project / ".venv/reco.sqlite3")}}

# Django 4.2 copies fields by assigning __class__ on an empty object. The
# blueapps field has a different layout on Python 3.11. Limit the workaround
# to the local migration process. Keep the field and its encryption behavior.
if sys.argv[1:2] == ["migrate"]:
    from blueapps.utils.crypto import SymmetricTextField

    def _copy_field(field):
        clone = object.__new__(type(field))
        clone.__dict__.update(field.__dict__)
        return clone

    SymmetricTextField.__copy__ = _copy_field
