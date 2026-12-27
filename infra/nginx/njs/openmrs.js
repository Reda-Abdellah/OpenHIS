// Second pass of the OpenMRS sign-in, see $openmrs_signed_in in nginx.conf.
// OpenMRS needs some 20 ms to update the roles of the user; wait much longer.
function login_again(r) {
    setTimeout(() => r.return(302, '/openmrs/oauth2login'), 1000);
}

export default { login_again };
