from bk_plugin.patch.urls import urlpatterns as template_urls
from blueapps.account.decorators import login_exempt
from django.conf import settings
from django.urls import re_path
from django.views.static import serve

urlpatterns = [
    re_path(r"^static/(?P<path>.*)$", login_exempt(serve), {"document_root": settings.STATICFILES_DIRS[0]}),
    *template_urls,
]
