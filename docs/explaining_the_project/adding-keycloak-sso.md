# Adding Keycloak SSO to a Third-Party Module

This guide documents the steps and non-obvious pitfalls for integrating Keycloak
OIDC single sign-on into a third-party application running inside the OpenHIS stack.
It is based on the working integrations for OpenELIS Global 2 and Odoo 17.

---

## Overview

OpenHIS runs Keycloak at `<public address>/keycloak/realms/openhis`, through nginx.
The public address is `OPENHIS_PUBLIC_URL`: `http://localhost`, or the `https://`
address given to `opm init`. Third-party apps authenticate against this realm using the Authorization
Code flow. The two pieces required are:

1. **A Keycloak client** in `infra/keycloak/openhis-realm.json`
2. **App-side OIDC configuration** (properties file, env vars, or config UI)

Additionally, nginx must route any OAuth2 callback URLs the app registers,
and the app must be able to reach the Keycloak discovery endpoint from inside
its container.

---

## Step 1 — Register a Keycloak client

Add a client entry to `infra/keycloak/openhis-realm.json.j2` in the `"clients"` array:

```json
{
  "clientId": "myapp-oidc",
  "name": "My App OIDC Client",
  "enabled": true,
  "clientAuthenticatorType": "client-secret",
  "secret": "myapp-oidc-secret",
  "redirectUris": [ "/myapp/login/oauth2/code/*" ],
  "webOrigins": [ "+" ],
  "standardFlowEnabled": true,
  "directAccessGrantsEnabled": false,
  "protocol": "openid-connect",
  "publicClient": false
}
```

**Write redirect URIs without an address**: Keycloak completes a path that starts
with `/` with the public address. The realm is imported once, so an address written
there would not follow `opm set-address`.

**The path must match** what the app puts in the `redirect_uri` parameter of the
authorization request. Check the app's documentation or its
startup logs to find the exact callback path.

The realm JSON is imported at Keycloak startup. To update a live running stack
without restarting Keycloak, use the Admin REST API:

```bash
KC_TOKEN=$(curl -s -X POST \
  'http://localhost/keycloak/realms/master/protocol/openid-connect/token' \
  -d 'grant_type=password&client_id=admin-cli&username=admin&password=admin' \
  | jq -r '.access_token')

# Find the internal UUID for your client:
curl -s -H "Authorization: Bearer $KC_TOKEN" \
  'http://localhost/keycloak/admin/realms/openhis/clients' \
  | jq '.[] | select(.clientId=="myapp-oidc") | .id'

# Update redirectUris:
curl -s -X PUT \
  "http://localhost/keycloak/admin/realms/openhis/clients/<UUID>" \
  -H "Authorization: Bearer $KC_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"redirectUris": ["/myapp/login/oauth2/code/*"]}'
```

---

## Step 2 — Expose the callback URL via nginx

The OAuth2 callback URL (where Keycloak redirects the browser after login) must
be routable through nginx. If it shares a prefix with the app's main location
block, no extra rule is needed. If it does not, add a dedicated location.

**Example — Odoo's callback is `/auth_oauth/signin`**, which is outside the
`/odoo/` prefix, so it needs its own block:

```nginx
# infra/nginx/nginx.conf.j2 — inside the ERP profile block
location /auth_oauth/ {
    proxy_pass         http://odoo_be;
    proxy_set_header   Host               $host;
    proxy_set_header   X-Forwarded-For    $proxy_add_x_forwarded_for;
    proxy_set_header   X-Forwarded-Proto  $public_scheme;
    proxy_set_header   X-Forwarded-Host   $host;
    proxy_read_timeout 300s;
}
```

Always edit `nginx.conf.j2` and regenerate — never hand-edit `nginx.conf`.

---

## Step 3 — Give the app the right address for each call

| Call | Made by | Address |
|---|---|---|
| Authorization, logout | the browser | `{{ OPENHIS_PUBLIC_URL }}/keycloak/realms/openhis/protocol/openid-connect/…` |
| Token, keys (JWKS), user info | the app | `http://keycloak:8080/keycloak/realms/openhis/protocol/openid-connect/…` |
| Issuer, compared with the `iss` of the tokens | nobody: only text | `{{ OPENHIS_PUBLIC_URL }}/keycloak/realms/openhis` |

Put the browser addresses in a `.j2` template next to the app's other settings
(`infra/openmrs/oauth2.properties.j2` is the simplest example), or read
`OPENHIS_PUBLIC_URL` from the environment (`infra/odoo/setup_oidc.py`).

**Never let the app call the public address.** From a container it can fail for
reasons that have nothing to do with the app: unknown name, self-signed
certificate, firewall, nginx not started. An app that only accepts an issuer and
downloads the rest (OIDC discovery) does exactly that. For OpenELIS,
`infra/openelis/ClientRegistrations.java` replaces the Spring class that does it.

---

## Step 4 — Configure the app's OIDC client

Each app has its own way to accept OIDC settings. Common patterns:

### A — Spring Security (OpenELIS-style)

OpenELIS Global 2 reads OIDC config from `/run/secrets/extra.properties`:

```properties
# infra/openelis/extra.properties.j2
org.itech.login.oauth=true
org.itech.login.oauth.config={{ OPENHIS_PUBLIC_URL }}/keycloak/realms/openhis
org.itech.login.oauth.clientID=openelis-oidc
org.itech.login.oauth.clientSecret=openelis-oidc-secret
```

Mount it in the compose service:

```yaml
volumes:
  - ../infra/openelis/extra.properties:/run/secrets/extra.properties:ro
```

The registration ID Spring Security derives from
`ClientRegistrations.fromOidcIssuerLocation()` defaults to the **issuer
hostname** (e.g., `localhost`), and so does our replacement. The authorization endpoint is therefore:

```
/OpenELIS-Global/oauth2/authorization/<host of the public address>
```

And the callback is:

```
/OpenELIS-Global/login/oauth2/code/<host of the public address>
```

Make sure the Keycloak `redirectUris` match the callback path exactly.

The Keycloak roles give the rights at each sign-in: see `RIGHTS` in
`infra/openelis/CustomSSOAuthenticationSuccessHandler.java`.

### B — Odoo (OAuth provider module)

Odoo reads its OIDC client from the database, pre-seeded by a setup script.
See `infra/odoo/setup_oidc.py` for the pattern. The important fields are
`auth_endpoint`, `token_endpoint`, `validation_endpoint` (JWKS URI), and
`client_id` / `client_secret`.

Who enters, and with which rights, is decided at each sign-in from the `roles` claim:
see `_openhis_groups` in `infra/odoo/auth_oauth_res_users.py`.

### Check who enters

With any new app, sign in as each kind of user, `patient` included, and check:

- what it shows to a user who has none of its roles (OpenELIS showed every patient, DEF-074);
- that a role taken away in Keycloak is lost at the next sign-in;
- that a user disabled in the dashboard is signed out. If the app asks Keycloak at the sign-in
  only, end its sessions from `services/integration-hub/app/user_sessions.py` (DEF-075);
- that people cannot sign up by themselves (Odoo let them, DEF-066).

---

## Step 5 — Ensure startup ordering

If the app fetches the OIDC discovery document at startup, it must not start
before Keycloak is healthy. Add a `depends_on` condition:

```yaml
# compose/profiles/<profile>.yml
services:
  myapp:
    depends_on:
      keycloak:
        condition: service_healthy
```

Without this, on a cold boot the app may start before Keycloak's HTTP listener
is ready, fail to load the OIDC configuration, and stay broken until manually
restarted.

---

## Step 6 — Fix the redirect_uri scheme (HTTP stacks only)

In development, OpenHIS runs on plain HTTP. This creates a conflict:

- nginx receives `http://` requests and proxies them to the app.
- If nginx sends `X-Forwarded-Proto: https`, Spring Security generates
  `redirect_uri=https://localhost/...`. Keycloak redirects the browser to
  `https://localhost`, which has no TLS listener → "unable to connect".
- If nginx sends `X-Forwarded-Proto: http` (i.e., `$scheme`), the Tomcat
  `web.xml` `CONFIDENTIAL` transport-guarantee fires and redirects to
  `https://localhost:8443` → same result.

The correct fix is to **remove the CONFIDENTIAL transport-guarantee** from the
app's `web.xml` and send `X-Forwarded-Proto: $scheme` from nginx (so Spring
generates `http://` redirect URIs).

For Tomcat-based apps that bundle `web.xml` inside a WAR:

1. Extract `web.xml` from the running container:

    ```bash
    docker cp openhis-<app>-1:/usr/local/tomcat/webapps/<App>/WEB-INF/web.xml \
        infra/<app>/web.xml
    ```

2. Change `<transport-guarantee>CONFIDENTIAL</transport-guarantee>` to `NONE`.

3. Mount a Tomcat context descriptor that points to this file **before** the
   WAR is read, using `altDDName` (avoids any race with WAR extraction):

    ```xml
    <!-- infra/<app>/Catalina/localhost/<App>.xml -->
    <?xml version="1.0" encoding="UTF-8"?>
    <Context altDDName="/opt/patches/web.xml" logEffectiveWebXml="false">
        <!-- Re-declare any JNDI resources from META-INF/context.xml here.
             The external descriptor REPLACES META-INF/context.xml entirely. -->
        <Resource auth="Container"
            driverClassName="org.postgresql.Driver"
            maxTotal="20" maxIdle="10" maxWaitMillis="-1"
            name="jdbc/LimsDS"
            type="javax.sql.DataSource"
            url="${datasource.url}"
            username="${datasource.username}"
            password="${datasource.password}" />
        <CookieProcessor
            className="org.apache.tomcat.util.http.Rfc6265CookieProcessor"
            sameSiteCookies="strict" />
    </Context>
    ```

4. Mount both files in the compose service:

    ```yaml
    volumes:
      - ../infra/<app>/web.xml:/opt/patches/web.xml:ro
      - ../infra/<app>/Catalina/localhost/<App>.xml:/usr/local/tomcat/conf/Catalina/localhost/<App>.xml:ro
    ```

> **Critical gotcha — `altDDName` replaces `META-INF/context.xml`**
>
> When Tomcat finds a context descriptor at
> `conf/Catalina/localhost/<App>.xml`, it uses it *instead of* the WAR's
> embedded `META-INF/context.xml`. Any JNDI `<Resource>` definitions that
> lived in `META-INF/context.xml` (datasource, connection pool, etc.) must be
> duplicated into the external descriptor. Missing them causes
> `connect URL 'null'` / `No suitable driver` errors at startup.

---

## Step 7 — Update the portal link

The portal card in `infra/portal/index.html` should link to the app's root URL.
Spring Security and equivalent frameworks automatically redirect unauthenticated
requests to the Keycloak login page — pointing directly to an `/oauth2/authorization/`
endpoint is not necessary once the CONFIDENTIAL redirect is fixed.

```html
<a class="card" href="/myapp/" target="_blank" data-roles="...">
  ...
  <div class="card-path">/myapp/</div>
```

---

## Pitfall Reference

| Symptom | Root cause | Fix |
|---|---|---|
| Browser: "unable to connect" on portal link | `redirect_uri=https://...` generated; no TLS listener | Fix `web.xml` CONFIDENTIAL + use `X-Forwarded-Proto: $public_scheme` in nginx |
| Keycloak: "Invalid parameter: redirect_uri" | Page opened on another address than `OPENHIS_PUBLIC_URL` | Open the public address, or change it with `opm set-address` |
| Tomcat redirects to `:8443` | `CONFIDENTIAL` transport-guarantee in `web.xml` still active | Use `altDDName` to load patched `web.xml` before WAR extraction |
| `connect URL 'null'` / `No suitable driver` at startup | External context descriptor replaced `META-INF/context.xml`; JNDI resource lost | Re-declare `<Resource>` in the external descriptor |
| `Unable to resolve Configuration with Issuer` at startup | The app downloads its settings from the public address | See step 3 |
| `Invalid Client Registration with Id: keycloak` | Wrong registration ID in the authorization URL | Use the issuer hostname as the ID (e.g., `/oauth2/authorization/localhost`) |
| OAuth callback returns 404 or SPA page | Callback path not routed through nginx | Add a dedicated `location` block for the callback prefix |
| OIDC discovery fails inside container | The app calls the public address | See step 3 |
| WAR deployed in 87 ms (extraction skipped) | Pre-created directory under `webapps/` prevented WAR extraction | Never `mkdir` under `webapps/` before Tomcat starts; use `altDDName` instead |
| Session cookie not sent after login | `<secure>true</secure>` in `web.xml` blocks cookies over HTTP | Remove or conditionally set `<secure>` in the patched `web.xml` |

---

## Files Typically Modified Per Integration

```
infra/keycloak/openhis-realm.json          — add Keycloak client
infra/nginx/nginx.conf.j2                  — add callback location if needed
infra/<app>/extra.properties               — OIDC client ID / secret / issuer
infra/<app>/web.xml                        — CONFIDENTIAL → NONE (Java/Tomcat apps)
infra/<app>/Catalina/localhost/<App>.xml   — altDDName + JNDI resource (Tomcat apps)
compose/profiles/<profile>.yml             — extra_hosts, depends_on, volume mounts
infra/portal/index.html                    — update card href
```
