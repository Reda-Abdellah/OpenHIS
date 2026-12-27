<%--
  Ends the sessions of one user: POST username=<Keycloak username>, by a user administrator.
  OpenELIS asks Keycloak at the sign-in only, and has no such function (DEF-075).
  Called by the integration-hub (app/services/openelis.py); put in place by
  Catalina/localhost/OpenELIS-Global.xml.
--%><%@ page session="false" contentType="application/json"
    import="java.lang.reflect.Field, org.apache.catalina.Session,
            org.springframework.security.core.Authentication,
            org.springframework.security.core.context.SecurityContext,
            org.springframework.security.oauth2.core.user.OAuth2User" %><%
    String username = request.getParameter("username");
    if (username == null || !"POST".equals(request.getMethod()) || !request.isUserInRole("USER_ACCOUNT_ADMINISTRATOR")) {
        response.sendError(403);
        return;
    }
    Object tomcat = application;    // facade -> ApplicationContext -> org.apache.catalina.Context
    for (int i = 0; i < 2; i++) {
        Field inside = tomcat.getClass().getDeclaredField("context");
        inside.setAccessible(true);
        tomcat = inside.get(tomcat);
    }
    int closed = 0;
    for (Session one : ((org.apache.catalina.Context) tomcat).getManager().findSessions()) {
        Object signedIn = one.isValid() ? one.getSession().getAttribute("SPRING_SECURITY_CONTEXT") : null;
        Authentication user = signedIn == null ? null : ((SecurityContext) signedIn).getAuthentication();
        if (user != null && user.getPrincipal() instanceof OAuth2User
                && username.equals(((OAuth2User) user.getPrincipal()).getAttribute("preferred_username"))) {
            one.expire();
            closed++;
        }
    }
%>{"closed": <%= closed %>}
