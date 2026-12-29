// Tells the server this tab has the app open (now, every 30 s and whenever it is shown again) and when it closes.
// Started from its launcher, the app stops once no tab is left (see presence.py).
(() => {
  const tab = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2);
  const say = state => {
    const body = JSON.stringify({tab, state});
    if (state === 'closed' && navigator.sendBeacon) navigator.sendBeacon('/api/presence', body);
    else fetch('/api/presence', {method: 'POST', body, keepalive: true}).catch(() => {});
  };
  say('open');
  setInterval(() => say('open'), 30000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') say('open'); });
  addEventListener('pagehide', () => say('closed'));
  addEventListener('pageshow', e => { if (e.persisted) say('open'); });   // back from the browser's page cache
})();
