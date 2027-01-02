import json
import logging

import requests

from odoo import _
from odoo.addons.auth_oauth.controllers.main import OAuthController, OAuthLogin
from odoo.http import fragment_to_query_string, request, route

_logger = logging.getLogger(__name__)


class OpenHISLogin(OAuthLogin):

    def list_providers(self):
        """Keycloak gives a code, and no token in the address of the page."""
        providers = super().list_providers()
        for provider in providers:
            provider["auth_link"] = provider["auth_link"].replace("response_type=token", "response_type=code")
        return providers

    @route()
    def web_login(self, *args, **kw):
        response = super().web_login(*args, **kw)
        if response.is_qweb and request.params.get("oauth_error") == "3":
            # Odoo's own text speaks of an invitation: here the Keycloak roles decide.
            response.qcontext["error"] = _("Your account has no access to Odoo. Ask the administrator of the "
                                           "platform for the role that you need.")
        return response


class OpenHISSignin(OAuthController):

    @route()
    @fragment_to_query_string
    def signin(self, **kw):
        if "code" in kw:
            provider = request.env["auth.oauth.provider"].sudo().browse(json.loads(kw["state"])["p"])
            answer = requests.post(provider.validation_endpoint.replace("/userinfo", "/token"), timeout=10, data={
                "grant_type": "authorization_code",
                "code": kw.pop("code"),
                "client_id": provider.client_id,
                # The same address as in list_providers(): Keycloak compares them.
                "redirect_uri": request.httprequest.url_root + "auth_oauth/signin",
            })
            if not answer.ok:
                _logger.error("Keycloak refuses the code: HTTP %s %s", answer.status_code, answer.text[:200])
                return request.redirect("/web/login?oauth_error=2", 303)
            kw["access_token"] = answer.json()["access_token"]
        return super().signin(**kw)
