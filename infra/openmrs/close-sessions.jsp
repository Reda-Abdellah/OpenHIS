<%--
  Ends the sessions of one user: ?username=<Keycloak username>, by a caller who may edit users.
  OpenMRS asks Keycloak at the sign-in only, and has no such function (DEF-075).
  Called by the integration-hub (app/services/openmrs.py); put in place by start.sh.

  With GET, because OpenMRS refuses a POST that does not come from its own pages. The
  Authorization header is required instead: a link on another site cannot send it.
--%><%@ page session="false" contentType="application/json"
    import="java.lang.reflect.Field, org.apache.catalina.Session, org.openmrs.User,
            org.openmrs.api.context.Context, org.openmrs.api.context.UserContext,
            org.openmrs.util.PrivilegeConstants, org.openmrs.web.WebConstants" %><%
    String username = request.getParameter("username");
    if (username == null || request.getHeader("Authorization") == null
            || !Context.hasPrivilege(PrivilegeConstants.EDIT_USERS)) {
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
        Object signedIn = one.isValid()
            ? one.getSession().getAttribute(WebConstants.OPENMRS_USER_CONTEXT_HTTPSESSION_ATTR) : null;
        User user = signedIn == null ? null : ((UserContext) signedIn).getAuthenticatedUser();
        if (user != null && username.equals(user.getUsername())) {
            one.expire();
            closed++;
        }
    }
%>{"closed": <%= closed %>}
