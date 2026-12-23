// Runs inside the provider page. Lists visible form controls and buttons and tags each
// with data-ia-id so the runner can address them later. Reads only; never changes values.
() => {
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const clean = t => (t || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const byIds = ids => clean((ids || '').split(/\s+/).map(id => document.getElementById(id)?.innerText).filter(Boolean).join(' '));
  let n = 0;
  const tag = el => el.dataset.iaId || (el.dataset.iaId = 'f' + (++n) + '-' + Math.random().toString(36).slice(2, 6));
  const labelOf = el => {
    if (el.getAttribute('aria-labelledby')) return byIds(el.getAttribute('aria-labelledby'));
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return clean(l.innerText); }
    const wrap = el.closest('label'); if (wrap) return clean(wrap.innerText);
    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || el.name || '');
  };
  const junk = t => !t || /\bundefined\b|\bnull\b|^(select|choose)$/i.test(t);
  // Nearest preceding label-like text inside the field's container (for unlabeled widgets).
  const nearby = el => {
    let a = el.parentElement;
    for (let i = 0; i < 5 && a; i++, a = a.parentElement) {
      const cands = [...a.querySelectorAll('label,legend,h2,h3,h4,[class*=label],[class*=Label],[class*=question]')]
        .filter(c => !c.contains(el) && visible(c) && (c.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
      const t = cands.length ? clean(cands[cands.length - 1].innerText) : '';
      if (t && !junk(t)) return t;
    }
    return '';
  };
  const questionOf = el => {
    const fs = el.closest('fieldset'); const lg = fs?.querySelector('legend');
    if (lg) return clean(lg.innerText);
    const group = el.closest('[role=radiogroup],[role=group]');
    if (group) return group.getAttribute('aria-labelledby') ? byIds(group.getAttribute('aria-labelledby')) : clean(group.getAttribute('aria-label'));
    return '';
  };
  const fields = [], groups = {};
  for (const el of document.querySelectorAll('input,select,textarea,[role=combobox],[role=radio],[role=checkbox],[role=switch]')) {
    if (!visible(el) && !(el.type === 'radio' || el.type === 'checkbox')) continue;
    const type = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea'
      : el.getAttribute('role') && el.tagName !== 'INPUT' ? el.getAttribute('role') : (el.type || 'text');
    if (['hidden', 'submit', 'button', 'image', 'reset', 'file', 'password'].includes(type)) continue;
    if ((type === 'radio' || type === 'checkbox') && !visible(el) && !visible(el.closest('label') || el)) continue;
    const id = tag(el);
    if (type === 'radio') {
      const key = el.name || questionOf(el) || id;
      const g = groups[key] || (groups[key] = { id, kind: 'radio', label: questionOf(el) || el.name || '', options: [], required: false, value: null });
      g.options.push({ id, label: labelOf(el) || clean(el.value) });
      g.required ||= el.required || el.getAttribute('aria-required') === 'true';
      if (el.checked || el.getAttribute('aria-checked') === 'true') g.value = labelOf(el);
      continue;
    }
    let lab = labelOf(el); if (junk(lab) || lab === el.name) lab = nearby(el) || lab;
    const f = { id, kind: type, label: lab, question: questionOf(el), name: el.name || '',
      required: el.required || el.getAttribute('aria-required') === 'true',
      value: type === 'checkbox' || type === 'switch' ? !!(el.checked || el.getAttribute('aria-checked') === 'true') : clean(el.value) };
    if (type === 'select') f.options = [...el.options].map(o => ({ value: o.value, label: clean(o.text) })).filter(o => o.label);
    if (el.getAttribute('autocomplete')) f.autocomplete = el.getAttribute('autocomplete');
    if (el.getAttribute('placeholder')) f.placeholder = clean(el.getAttribute('placeholder'));
    if (el.min) f.min = el.min; if (el.max) f.max = el.max;
    fields.push(f);
  }
  for (const g of Object.values(groups)) {
    if (!g.label) g.label = g.options.map(o => o.label).join(' / ');
    fields.push(g);
  }
  // Open suggestion lists (address lookups, custom dropdowns) become one pick-one field.
  for (const list of document.querySelectorAll('[role=listbox]')) {
    if (!visible(list) || list.tagName === 'SELECT') continue;
    const options = [...list.querySelectorAll('[role=option]')].filter(visible)
      .map(o => ({ id: tag(o), label: clean(o.innerText || o.getAttribute('aria-label')) })).filter(o => o.label).slice(0, 30);
    if (!options.length) {
      // Closed custom dropdown: options appear only after a click.
      const own = document.querySelector(`label[for="${CSS.escape(list.id || '-')}"]`);
      const lbl = list.getAttribute('aria-labelledby') ? byIds(list.getAttribute('aria-labelledby'))
        : clean(list.getAttribute('aria-label')) || (own ? clean(own.innerText) : '') || questionOf(list)
        || clean(list.closest('div')?.parentElement?.querySelector('label')?.innerText);
      const shown = clean(list.innerText);
      fields.push({ id: tag(list), kind: 'dropdown', label: (!junk(lbl) && lbl) || nearby(list) || list.id || 'Dropdown', value: /^(select|choose|--|—|)$/i.test(shown) ? '' : shown, required: false, options: [] });
      continue;
    }
    const owner = document.querySelector(`[aria-controls="${CSS.escape(list.id || '-')}"],[aria-owns="${CSS.escape(list.id || '-')}"]`);
    fields.push({ id: tag(list), kind: 'listbox', label: clean(list.getAttribute('aria-label')) || (owner ? labelOf(owner) : 'Choose a suggestion'), options, value: null, required: false });
  }
  const buttons = [];
  for (const el of document.querySelectorAll('button,[role=button],input[type=submit],input[type=button],a')) {
    if (!visible(el) || el.disabled) continue;
    const text = clean(el.innerText || el.value || el.getAttribute('aria-label'));
    if (!text || text.length > 80) continue;
    if (el.tagName === 'A' && !/quote|soumission|start|begin|continue|next|commencer|suivant/i.test(text)) continue;
    buttons.push({ id: tag(el), text, kind: el.tagName === 'A' ? 'link' : 'button', href: el.tagName === 'A' ? el.href : '' });
  }
  const main = document.querySelector('main') || document.body;
  return { url: location.href, title: document.title, fields, buttons: buttons.slice(0, 40),
    text: (main.innerText || '').replace(/\n{3,}/g, '\n\n').slice(0, 6000),
    captcha: [...document.querySelectorAll('iframe')].some(f => visible(f) && (/hcaptcha|turnstile|challenges\.cloudflare/.test(f.src)
      || (/recaptcha/.test(f.src) && !/size=invisible/.test(f.src) && (/bframe/.test(f.src) ? f.offsetHeight > 100 : /anchor/.test(f.src) && f.offsetWidth > 280))))
      || !!document.querySelector('#challenge-form,#challenge-stage'),
    refused: /access denied|you don't have permission to access|request (was )?blocked|unusual traffic|pardon our interruption/i.test(document.body.innerText.slice(0, 2000)) };
}
