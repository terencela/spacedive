// Spacedive's side of BimCraft's assistant channel (host.js "Studio's window channel": control.request / control.response).
// Injected before the page loads. Also turns on Settings › Assistants (read + edit) for this browser profile only.
(() => {
  try {
    // BimCraft reads Settings › Assistants from its own "bimcraft.settings"; other CadCraft apps from cadcraft.assistants.<app>.
    const cur = JSON.parse(localStorage.getItem('bimcraft.settings') || '{}') || {};
    cur.assistants = { enabled: true, groups: ['read', 'edit'] };
    localStorage.setItem('bimcraft.settings', JSON.stringify(cur));
    localStorage.setItem('cadcraft.assistants.bimcraft', JSON.stringify({ enabled: true, groups: ['read', 'edit'] }));
  } catch (e) { /* private mode */ }
  const handlers = {};
  const waiting = {};
  window.cadcraftStudio = {
    on(type, fn) { (handlers[type] = handlers[type] || []).push(fn); return () => { handlers[type] = (handlers[type] || []).filter((f) => f !== fn); }; },
    post(type, data) { if (type === 'control.response' && data && waiting[data.rid]) { waiting[data.rid](data.answer); delete waiting[data.rid]; } },
  };
  let n = 0;
  window.__jev = {
    ready: () => (handlers['control.request'] || []).length > 0,
    call(message, timeoutMs = 30000) {
      const rid = 'jev' + (++n);
      return new Promise((resolve) => {
        waiting[rid] = resolve;
        setTimeout(() => { if (waiting[rid]) { delete waiting[rid]; resolve({ error: { message: 'timeout' } }); } }, timeoutMs);
        for (const fn of handlers['control.request'] || []) fn({ rid, sid: 'jev', client: { name: 'Spacedive' }, message }, { from: 'jev' });
      });
    },
  };
})();
