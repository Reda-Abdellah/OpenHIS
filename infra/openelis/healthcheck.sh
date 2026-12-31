#!/bin/bash
# Healthy when OpenELIS says so. When its application stopped during its start,
# because its database came later than itself for instance, Tomcat goes on and
# redirects every request for ever: end the container, Docker starts it again.
answer="$(curl -s -w ' %{http_code}' http://127.0.0.1:8080/OpenELIS-Global/health)"
case "$answer" in
    *'"UP"'*) exit 0 ;;
    *" 302") echo "OpenELIS is dead: ending the container"; kill 1 ;;
esac
exit 1
