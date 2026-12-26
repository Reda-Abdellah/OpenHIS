/**
 * Added by nginx to the pages of Orthanc Explorer, which shows an empty list and
 * no error when Orthanc refuses a request or does not answer.
 */
window.jQuery?.(document).ajaxError((event, { status, statusText }) => {
  // jQuery also comes here for a cancelled request, and for an answer it cannot parse.
  const failed = status ? status >= 400 && status !== 404 : statusText === 'error';
  if (!failed || document.getElementById('openhis-warning')) return;
  const why = {
    401: 'Your session is over: open the OpenHIS portal to sign in, then reload this page.',
    403: 'Your account is not allowed to see the images.',
  }[status] || 'Orthanc does not answer.';
  const bar = document.createElement('div');
  bar.id = 'openhis-warning';
  bar.setAttribute('role', 'alert');
  bar.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:12px 16px;' +
    'background:#b42318;color:#fff;font:600 15px/1.4 system-ui,sans-serif;text-align:center';
  bar.textContent = `${why} What you see may be incomplete.`;
  document.body.append(bar);
});
