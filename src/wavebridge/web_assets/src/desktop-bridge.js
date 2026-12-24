/* WaveBridge v0.19.1 — portless desktop transport bridge.
 *
 * In the Windows desktop build the viewer is NOT served by an HTTP server:
 * WebView2 maps https://wavebridge.local/ to the local web/ (web_assets) folder
 * (CoreWebView2.SetVirtualHostNameToFolderMapping), so static files load without
 * any TCP port.  /api/* requests are routed by this shim to the Python side via
 * window.pywebview.api.wb_api(method, path, body) — the in-process LocalApi that
 * reuses WaveBridgeHandler's routing.
 *
 * In a browser / the `wavebridge view` HTTP viewer the hostname is not
 * wavebridge.local, so this file is a no-op and the normal fetch() is used.
 */
(function () {
  'use strict';
  if (location.hostname !== 'wavebridge.local') return;
  if (typeof window.fetch !== 'function') return;

  var nativeFetch = window.fetch.bind(window);
  var API_PREFIX = '/api/';

  function whenReady() {
    return new Promise(function (resolve, reject) {
      var n = 0;
      (function check() {
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.wb_api === 'function') {
          return resolve(window.pywebview.api);
        }
        if (++n > 800) return reject(new Error('WaveBridge desktop bridge is not ready'));
        setTimeout(check, 25);
      })();
    });
  }

  function makeResponse(res) {
    var body = res && typeof res.body === 'string' ? res.body : '';
    var status = (res && res.status) || 200;
    var headers = { 'Content-Type': (res && res.content_type) || 'application/json; charset=utf-8' };
    return new Response(body, { status: status, headers: headers });
  }

  window.fetch = function (input, init) {
    var raw = typeof input === 'string' ? input : (input && input.url) ? input.url : String(input);
    var url;
    try { url = new URL(raw, location.href); } catch (e) { return nativeFetch(input, init); }
    if (url.hostname !== 'wavebridge.local' || url.pathname.indexOf(API_PREFIX) !== 0) {
      return nativeFetch(input, init);
    }
    var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    var bodyText = null;
    if (init && init.body != null) {
      bodyText = typeof init.body === 'string' ? init.body : String(init.body);
    }
    var signal = init && init.signal;
    if (signal && signal.aborted) {
      return Promise.reject(new DOMException('Aborted', 'AbortError'));
    }
    return whenReady().then(function (api) {
      return api.wb_api(method, url.pathname + url.search, bodyText);
    }).then(function (res) {
      if (signal && signal.aborted) throw new DOMException('Aborted', 'AbortError');
      return makeResponse(res);
    });
  };
})();
