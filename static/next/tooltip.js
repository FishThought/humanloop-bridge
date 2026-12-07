/* Global unified above-element tooltip controller (ported from original HumanLoop). */
(() => {
  'use strict';
  const TARGET_SELECTOR = 'button, [role="button"], [data-tooltip], [title]';
  let bubble = null;
  let activeEl = null;

  function ensureBubble() {
    if (bubble) return bubble;
    bubble = document.createElement('div');
    bubble.className = 'hl-tooltip';
    bubble.setAttribute('role', 'tooltip');
    bubble.setAttribute('aria-hidden', 'true');
    document.body.appendChild(bubble);
    return bubble;
  }

  function findTooltipTarget(node) {
    if (!node || node.nodeType !== 1) return null;
    const el = node.closest(TARGET_SELECTOR);
    if (!el) return null;
    if (el.classList.contains('node-command') && el.querySelector('.node-command-tooltip')) {
      if (el.hasAttribute('title')) el.removeAttribute('title');
      return null;
    }
    if (el.classList.contains('canvas-node-select') && el.closest('.canvas-node.selected')) {
      return null;
    }
    if (el.hasAttribute('title')) {
      const raw = (el.getAttribute('title') || '').trim();
      el.removeAttribute('title');
      if (raw && !el.dataset.tooltip) el.dataset.tooltip = raw;
    }
    return (el.dataset.tooltip || '').trim() ? el : null;
  }

  function positionBubble(el) {
    const tip = ensureBubble();
    const rect = el.getBoundingClientRect();
    const gap = 9;
    const pad = 10;
    const tipW = tip.offsetWidth;
    const tipH = tip.offsetHeight;
    const anchorX = rect.left + rect.width / 2;

    let left = anchorX - tipW / 2;
    left = Math.max(pad, Math.min(window.innerWidth - tipW - pad, left));

    let top = rect.top - tipH - gap;
    let placement = 'top';
    if (top < pad && el.dataset.tooltipPlacement !== 'top' && rect.bottom + tipH + gap <= window.innerHeight - pad) {
      top = rect.bottom + gap;
      placement = 'bottom';
    } else if (top < pad) {
      top = pad;
    }

    const arrowX = Math.max(12, Math.min(tipW - 12, anchorX - left));
    tip.dataset.placement = placement;
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
    tip.style.setProperty('--hl-arrow-x', `${Math.round(arrowX)}px`);
  }

  function show(el) {
    const text = (el.dataset.tooltip || '').trim();
    if (!text) return;
    activeEl = el;
    const tip = ensureBubble();
    const host = el.closest('dialog[open]') || document.body;
    if (tip.parentElement !== host) host.append(tip);
    tip.textContent = text;
    tip.classList.add('is-visible');
    tip.setAttribute('aria-hidden', 'false');
    positionBubble(el);
  }

  function hide() {
    activeEl = null;
    if (!bubble) return;
    bubble.classList.remove('is-visible');
    bubble.setAttribute('aria-hidden', 'true');
  }

  document.addEventListener('pointerover', event => {
    const el = findTooltipTarget(event.target);
    if (el && el !== activeEl) show(el);
    else if (!el && activeEl) hide();
  }, true);

  document.addEventListener('pointerout', event => {
    if (!activeEl) return;
    const next = event.relatedTarget ? findTooltipTarget(event.relatedTarget) : null;
    if (next === activeEl) return;
    if (next) show(next);
    else hide();
  }, true);

  document.addEventListener('focusin', event => {
    const el = findTooltipTarget(event.target);
    if (el) show(el);
  }, true);

  document.addEventListener('focusout', () => hide(), true);
  document.addEventListener('pointerdown', () => hide(), true);
  document.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); }, true);
  window.addEventListener('scroll', () => { if (activeEl) positionBubble(activeEl); }, true);
  window.addEventListener('resize', () => { if (activeEl) positionBubble(activeEl); });
})();
