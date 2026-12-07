'use strict';
globalThis.UIForms = (() => {
 const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
 };

 function createIcon(tone) {
  const svgNS = 'http://www.w3.org/2000/svg';
  const wrap = el('span', undefined, 'hl-dialog-icon is-' + tone);
  wrap.setAttribute('aria-hidden', 'true');
  const svg = document.createElementNS(svgNS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', '18');
  svg.setAttribute('height', '18');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  const paths = tone === 'danger'
   ? ['M3 6h18', 'M8 6V4h8v2', 'M19 6l-1 14H6L5 6', 'M10 11v5', 'M14 11v5']
   : tone === 'warning'
    ? ['M12 9v4', 'M12 17h.01', 'M10.3 3.9 1.8 18.2A2 2 0 0 0 3.5 21h17a2 2 0 0 0 1.7-2.8L13.7 3.9a2 2 0 0 0-3.4 0Z']
    : ['M12 3v18', 'M3 12h18'];
  for (const d of paths) {
   const p = document.createElementNS(svgNS, 'path');
   p.setAttribute('d', d);
   svg.append(p);
  }
  wrap.append(svg);
  return wrap;
 }

 function openShell({ title, badge, tone = 'default', onCancel }) {
  const d = el('dialog', undefined, 'hl-dialog is-' + tone);
  const head = el('div', undefined, 'hl-dialog-head');
  const headLeft = el('div', undefined, 'hl-dialog-head-left');
  const titleWrap = el('div', undefined, 'hl-dialog-title-wrap');
  const h = el('h2', title);
  titleWrap.append(h);
  if (badge) titleWrap.append(el('span', badge, 'hl-dialog-badge is-' + tone));
  headLeft.append(createIcon(tone), titleWrap);
  const closeBtn = el('button', '×', 'hl-dialog-close');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', '关闭弹窗');
  closeBtn.onclick = () => onCancel();
  head.append(headLeft, closeBtn);
  const body = el('div', undefined, 'hl-dialog-body');
  const footer = el('div', undefined, 'hl-dialog-footer');
  d.addEventListener('click', e => {
   if (e.target === d) onCancel();
  });
  d.addEventListener('cancel', e => {
   e.preventDefault();
   onCancel();
  });
  d.append(head, body, footer);
  document.body.append(d);
  return { d, body, footer };
 }

 function confirm(opts) {
  const cfg = typeof opts === 'string' ? { title: '确认操作', message: opts } : (opts || {});
  const tone = cfg.tone || 'default';
  return new Promise(resolve => {
   let settled = false;
   const finish = val => {
    if (settled) return;
    settled = true;
    d.close();
    d.remove();
    resolve(val);
   };
   const { d, body, footer } = openShell({
    title: cfg.title || '确认操作',
    badge: cfg.badge || '',
    tone,
    onCancel: () => finish(false)
   });
   if (cfg.message) body.append(el('p', cfg.message, 'hl-dialog-message'));
   if (cfg.detail) body.append(el('div', cfg.detail, 'hl-dialog-detail'));
   const cancelBtn = el('button', cfg.cancelText || '取消', 'hl-dialog-btn');
   cancelBtn.type = 'button';
   cancelBtn.onclick = () => finish(false);
   const okCls = tone === 'danger'
    ? 'hl-dialog-btn is-danger'
    : tone === 'warning'
     ? 'hl-dialog-btn is-warning'
     : 'hl-dialog-btn is-primary';
   const okBtn = el('button', cfg.confirmText || '确认', okCls);
   okBtn.type = 'button';
   okBtn.onclick = () => finish(true);
   footer.append(cancelBtn, okBtn);
   d.showModal();
   (tone === 'danger' ? cancelBtn : okBtn).focus();
  });
 }

 function prompt(opts) {
  const cfg = opts || {};
  const tone = cfg.tone || 'default';
  return new Promise(resolve => {
   let settled = false;
   const finish = val => {
    if (settled) return;
    settled = true;
    d.close();
    d.remove();
    resolve(val);
   };
   const { d, body, footer } = openShell({
    title: cfg.title || '输入内容',
    badge: cfg.badge || '',
    tone,
    onCancel: () => finish(null)
   });
   const form = el('form', undefined, 'hl-dialog-form');
   if (cfg.message) form.append(el('p', cfg.message, 'hl-dialog-message'));
   if (cfg.label) {
    const lbl = el('label', cfg.label, 'hl-dialog-label');
    form.append(lbl);
   }
   const input = el('input', undefined, 'hl-dialog-input');
   input.type = cfg.inputType || 'text';
   input.value = cfg.value || '';
   if (cfg.placeholder) input.placeholder = cfg.placeholder;
   if (cfg.maxLength) input.maxLength = cfg.maxLength;
   input.setAttribute('aria-label', cfg.label || cfg.title || '输入内容');
   const error = el('p', '', 'hl-dialog-error');
   error.hidden = true;
   form.append(input, error);
   if (cfg.detail) form.append(el('div', cfg.detail, 'hl-dialog-detail'));

   const cancelBtn = el('button', cfg.cancelText || '取消', 'hl-dialog-btn');
   cancelBtn.type = 'button';
   cancelBtn.onclick = () => finish(null);
   const saveBtn = el('button', cfg.confirmText || '保存', 'hl-dialog-btn is-primary');
   saveBtn.type = 'submit';
   footer.append(cancelBtn, saveBtn);
   form.append(footer);
   body.append(form);

   form.onsubmit = e => {
    e.preventDefault();
    const v = input.value.trim();
    const msg = (!v && !cfg.allowEmpty)
     ? (cfg.emptyMessage || '内容不能为空')
     : (cfg.validate ? cfg.validate(v) : '');
    if (msg) {
     error.textContent = msg;
     error.hidden = false;
     input.focus();
     return;
    }
    finish(v);
   };
   input.oninput = () => { error.hidden = true; error.textContent = ''; };
   d.showModal();
   input.focus();
   input.select();
  });
 }

 function alert(opts) {
  const cfg = typeof opts === 'string' ? { title: '提示', message: opts } : (opts || {});
  const tone = cfg.tone || 'default';
  return new Promise(resolve => {
   let settled = false;
   const finish = () => {
    if (settled) return;
    settled = true;
    d.close();
    d.remove();
    resolve();
   };
   const { d, body, footer } = openShell({
    title: cfg.title || '提示',
    badge: cfg.badge || '',
    tone,
    onCancel: finish
   });
   if (cfg.message) body.append(el('p', cfg.message, 'hl-dialog-message'));
   if (cfg.detail) body.append(el('div', cfg.detail, 'hl-dialog-detail'));
   const okBtn = el('button', cfg.confirmText || '知道了', 'hl-dialog-btn is-primary');
   okBtn.type = 'button';
   okBtn.onclick = finish;
   footer.append(okBtn);
   d.showModal();
   okBtn.focus();
  });
 }

 function text(title, label, value = '', validate = () => '') {
  return prompt({
   title,
   label,
   value,
   maxLength: 80,
   emptyMessage: '名称不能为空',
   confirmText: '保存',
   cancelText: '取消',
   validate
  });
 }

 return { confirm, prompt, alert, text };
})();
