#!/bin/bash
# Healthy when OpenMRS is started, with its sign-in page (see start.sh) and its REST API.
# Java prepares each class at its first use, and only once: when the database is away at
# that moment, the REST API answers 500 until the next start, and nobody can sign in. End
# the container then, Docker starts it again (DEF-134).
URL=http://localhost:8080/openmrs
curl -sf -o /dev/null "$URL/health/started" && curl -sf -o /dev/null "$URL/oauth2login" || exit 1
case "$(curl -s "$URL/ws/rest/v1/session")" in
    *'"authenticated"'*) exit 0 ;;
    *"Could not initialize class"*) echo "OpenMRS has lost its REST API: ending the container"; kill 1 ;;
esac
exit 1
