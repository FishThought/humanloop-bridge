/* NumberFlow-style spring-rolling digit clock (zero-dependency, offline-ready). */
'use strict';
globalThis.NumberFlowClock = {
  mount(container) {
    if (!container) {
      return { setSeconds() {}, setState() {}, setEmpty() {} };
    }
    container.classList.add('nf-clock');
    container.replaceChildren();
    const digits = [];
    const buildDigit = () => {
      const slot = document.createElement('span');
      slot.className = 'nf-digit';
      slot.setAttribute('aria-hidden', 'true');
      const reel = document.createElement('span');
      reel.className = 'nf-reel';
      for (let i = 0; i <= 9; i++) {
        const cell = document.createElement('span');
        cell.textContent = String(i);
        reel.append(cell);
      }
      slot.append(reel);
      container.append(slot);
      return { slot, reel, value: -1 };
    };
    const buildSep = () => {
      const sep = document.createElement('span');
      sep.className = 'nf-sep';
      sep.setAttribute('aria-hidden', 'true');
      sep.textContent = ':';
      container.append(sep);
    };
    digits.push(buildDigit(), buildDigit());
    buildSep();
    digits.push(buildDigit(), buildDigit());
    buildSep();
    digits.push(buildDigit(), buildDigit());

    const sr = document.createElement('span');
    sr.className = 'nf-sr-only';
    container.append(sr);

    let lastText = '';
    const applyChars = (chars, label) => {
      for (let i = 0; i < digits.length; i++) {
        const ch = chars[i];
        const d = digits[i];
        if (ch === '-') {
          d.slot.classList.add('is-empty');
          d.value = -1;
        } else {
          const num = Number(ch);
          d.slot.classList.remove('is-empty');
          if (d.value !== num) {
            if (d.value === -1) {
              d.reel.style.transition = 'none';
              d.reel.style.setProperty('--nf-digit', String(num));
              void d.reel.offsetHeight;
              d.reel.style.transition = '';
            } else {
              d.reel.style.setProperty('--nf-digit', String(num));
            }
            d.value = num;
          }
        }
      }
      if (label !== lastText) {
        sr.textContent = label;
        lastText = label;
      }
    };

    return {
      setSeconds(totalSeconds) {
        const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
        const h = Math.min(99, Math.floor(sec / 3600));
        const m = Math.floor((sec % 3600) / 60);
        const s = sec % 60;
        const pad = n => String(n).padStart(2, '0');
        const hh = pad(h), mm = pad(m), ss = pad(s);
        applyChars([hh[0], hh[1], mm[0], mm[1], ss[0], ss[1]], `${hh}:${mm}:${ss}`);
      },
      setState(state) {
        container.dataset.state = state || 'idle';
      },
      setEmpty() {
        container.dataset.state = 'idle';
        applyChars(['-', '-', '-', '-', '-', '-'], '--:--:--');
      }
    };
  }
};
