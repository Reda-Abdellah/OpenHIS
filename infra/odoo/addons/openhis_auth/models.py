from odoo import api, fields, models
from odoo.addons.auth_signup.models.res_users import SignupError
from odoo.exceptions import AccessDenied, UserError


class ResUsers(models.Model):
    _inherit = "res.users"

    @api.model
    def _openhis_groups(self, roles):
        """The groups that the Keycloak roles give; none means no access (DEF-066)."""
        groups = self.env["res.groups"]
        if "admin" in roles:
            groups |= self.env.ref("base.user_admin").group_ids
        if "pharmacist" in roles:
            groups |= self.env.ref("stock.group_stock_user", raise_if_not_found=False) or groups
        return groups

    @api.model
    def _auth_oauth_signin(self, provider, validation, params):
        """Odoo's own version lets everybody in, as an external user."""
        oauth_uid = validation["user_id"]
        roles = validation.get("roles") or []
        groups = self._openhis_groups(roles)
        oauth_user = self.with_context(active_test=False).search(
            [("oauth_uid", "=", oauth_uid), ("oauth_provider_id", "=", provider)])
        if not groups:
            oauth_user.write({"active": False})  # also ends the sessions that are open
            raise AccessDenied()
        if not oauth_user:
            if self.env.context.get("no_user_creation"):
                return None
            try:
                oauth_user = self._create_user_from_template(
                    self._generate_signup_values(provider, validation, params))
            except (SignupError, UserError) as error:
                raise AccessDenied() from error
        values = {"active": True, "oauth_access_token": params["access_token"]}
        was_admin = oauth_user.has_group("base.group_erp_manager") and "admin" not in roles
        if was_admin or not oauth_user._is_internal():
            values["group_ids"] = [fields.Command.set(groups.ids)]
        else:  # keep the rights that were added by hand in Odoo
            values["group_ids"] = [fields.Command.link(group.id) for group in groups]
        oauth_user.write(values)
        return oauth_user.login
