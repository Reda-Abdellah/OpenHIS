/**
 * Signs the user in and keeps the openhis_token cookie valid while the page is open.
 *
 * The guards of nginx and some pages read this cookie. Its token lasts 5 minutes, so
 * every staff page loads this script and waits for `openhisSession.ready`, which gives
 * the Keycloak session. The patient portal has a sign-in of its own.
 */
window.openhisSession = (() => {
  let kc;

  function setCookie(value, options = '') {
    document.cookie = `openhis_token=${value}; path=/; SameSite=Lax${options}` +
      (location.protocol === 'https:' ? '; Secure' : '');
  }

  /** Shows a message that stays over the page. Loading it again signs the user in if needed. */
  function warn(text) {
    if (document.getElementById('openhis-warning')) return;
    const bar = document.createElement('div');
    bar.id = 'openhis-warning';
    bar.setAttribute('role', 'alert');
    bar.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:12px 16px;' +
      'background:#b42318;color:#fff;font:600 15px/1.4 system-ui,sans-serif;text-align:center';
    const button = document.createElement('button');
    button.textContent = 'Reload the page';
    button.style.cssText = 'margin-left:14px;padding:4px 12px;border:0;border-radius:4px;' +
      'background:#fff;color:#b42318;font:inherit;cursor:pointer';
    button.onclick = () => location.reload();
    bar.append(text, button);
    document.body.append(bar);
  }

  /** Call it before a request: the token may have expired while the computer slept. */
  async function renew() {
    try {
      if (await kc.updateToken(120)) setCookie(kc.token);
    } catch {
      // Keycloak may be out of reach for a moment only: the token is still valid then.
      if (!kc.token || kc.isTokenExpired()) {
        warn('Your session is over. Copy any unsaved text before you reload the page.');
      }
    }
  }

  async function start() {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = '/keycloak/js/keycloak.min.js';
      script.onload = resolve;
      script.onerror = () => reject(new Error('The sign-in service does not answer.'));
      document.head.append(script);
    });
    kc = new Keycloak({ url: '/keycloak', realm: 'openhis', clientId: 'openhis-spa' });
    await kc.init({ onLoad: 'login-required', checkLoginIframe: false })
      .catch(() => { throw new Error('The sign-in has failed.'); });
    // Without this, Keycloak leaves the page without a word when the session ends.
    kc.loginRequired = false;
    setCookie(kc.token);
    setInterval(renew, 30000);
    // The timer does not run while the computer sleeps.
    document.addEventListener('visibilitychange', () => document.hidden || renew());
    return kc;
  }

  function logout() {
    setCookie('', '; max-age=0');
    kc.logout({ redirectUri: location.href });
  }

  return { ready: start(), renew, warn, logout };
})();
