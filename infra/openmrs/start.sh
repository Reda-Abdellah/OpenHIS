#!/bin/bash
# Starts OpenMRS, and starts it once more when its sign-in page is missing.
#
# The oauth2login module can add its page (/openmrs/oauth2login) only while
# Tomcat starts. When OpenMRS installs itself or upgrades its database, it loads
# the modules after that: every sign-in then answers 404 until the next start.
URL=http://localhost:8080/openmrs

start() {
  /openmrs/startup.sh & pid=$!
  until curl -sf -o /dev/null "$URL/health/started"; do
    kill -0 "$pid" 2>/dev/null || { wait "$pid"; exit; }
    sleep 5
  done
  # After each start: Tomcat unpacks OpenMRS again, which removes the page.
  cp /openhis/close-sessions.jsp /usr/local/tomcat/webapps/openmrs/
}

start

if [ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/oauth2login")" = 404 ]; then
  echo "OpenHIS: the sign-in page is missing after the installation, starting OpenMRS once more."
  # Not `catalina.sh stop`: OpenMRS leaves threads that keep the process alive.
  for child in $(cat "/proc/$pid/task/$pid/children"); do
    [ "$(cat "/proc/$child/comm")" = java ] && kill "$child"
  done
  wait "$pid"
  start
fi

# Tomcat writes each request in a file, with the name of who is searched, and never deletes
# them. nginx has this log.
while kill -0 "$pid" 2>/dev/null; do
  truncate -c -s 0 /usr/local/tomcat/logs/localhost_access_log.*
  sleep 5
done
wait "$pid"
