/*
 * Replaces the class of the same name in Spring Security 6.2.8, for OpenELIS.
 *
 * The original downloads the sign-in settings from the public address, once, while
 * OpenELIS starts. If the container cannot reach that address (unknown name,
 * certificate it does not trust, firewall, nginx not up yet), OpenELIS never starts.
 *
 * Here nothing is downloaded: the browser is sent to the public address, and
 * OpenELIS calls Keycloak inside the Docker network. The issuer stays the public
 * address, which is what Keycloak writes in the tokens and Spring Security checks.
 *
 * Loaded through <PreResources> in infra/openelis/Catalina/localhost/OpenELIS-Global.xml.
 * Compile again after a change, from this directory, with the jars of the WAR:
 *   docker run --rm -v "$PWD":/src -v <dir with WEB-INF/lib/*.jar>:/jars:ro \
 *     eclipse-temurin:21-jdk javac -proc:none -cp '/jars/*' /src/ClientRegistrations.java
 */
package org.springframework.security.oauth2.client.registration;

import java.net.URI;
import java.util.Map;
import org.springframework.security.oauth2.core.AuthorizationGrantType;
import org.springframework.security.oauth2.core.ClientAuthenticationMethod;
import org.springframework.security.oauth2.core.oidc.IdTokenClaimNames;

public final class ClientRegistrations {

    private static final String INTERNAL = "http://keycloak:8080";

    private ClientRegistrations() {
    }

    /** The only method OpenELIS calls. */
    public static ClientRegistration.Builder fromOidcIssuerLocation(String issuer) {
        URI uri = URI.create(issuer);
        String browser = issuer + "/protocol/openid-connect";
        String server = INTERNAL + uri.getPath() + "/protocol/openid-connect";
        return ClientRegistration.withRegistrationId(uri.getHost())
                .clientName(issuer)
                .issuerUri(issuer)
                .userNameAttributeName(IdTokenClaimNames.SUB)
                .authorizationGrantType(AuthorizationGrantType.AUTHORIZATION_CODE)
                .clientAuthenticationMethod(ClientAuthenticationMethod.CLIENT_SECRET_BASIC)
                .redirectUri("{baseUrl}/{action}/oauth2/code/{registrationId}")
                .authorizationUri(browser + "/auth")
                .providerConfigurationMetadata(Map.of("end_session_endpoint", browser + "/logout"))
                .tokenUri(server + "/token")
                .jwkSetUri(server + "/certs")
                .userInfoUri(server + "/userinfo");
    }
}
