(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  function setNotice(id, message = '') {
    const node = $(id);
    if (!node) return;
    node.textContent = message;
    node.hidden = !message;
  }

  function setAuthMode(mode) {
    if (!['login', 'register', 'support'].includes(mode)) mode = 'login';
    setNotice('auth-login-error');
    setNotice('auth-register-error');

    for (const button of document.querySelectorAll('.auth-mode-btn')) {
      const match = button.dataset.authMode === mode;
      button.classList.toggle('active', match);
      if (match) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    }

    for (const panel of document.querySelectorAll('.auth-panel')) {
      panel.hidden = panel.dataset.authPanel !== mode;
    }

    $('main-info-col').scrollTop = 0;
    const firstInput = document.querySelector(`.auth-panel[data-auth-panel="${mode}"] input`);
    firstInput?.focus({ preventScroll: true });
  }

  function initSlideshow() {
    const slides = Array.from(document.querySelectorAll('#auth-art .start-slide'));
    if (slides.length < 2) return;
    let current = 0;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    setInterval(() => {
      if (document.hidden || reduced.matches) return;
      const next = (current + 1) % slides.length;
      slides[current].classList.remove('active');
      slides[next].classList.add('active');
      current = next;
    }, 3800);
  }

  document.addEventListener('DOMContentLoaded', () => {
    for (const button of document.querySelectorAll('.auth-mode-btn')) {
      button.onclick = () => setAuthMode(button.dataset.authMode);
    }

    for (const mode of ['login', 'register']) {
      const form = $(`auth-${mode}-form`);
      form.onsubmit = async (event) => {
        event.preventDefault();
        const notice = `auth-${mode}-error`;
        setNotice(notice);
        if (!form.reportValidity()) return;
        const { name, email, password, password_confirm } = Object.fromEntries(new FormData(form));
        if (mode === 'register' && password !== password_confirm) {
          setNotice(notice, 'Пароли не совпадают.');
          return;
        }
        const body = mode === 'register' ? { name: name.trim(), email, password } : { email, password };
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        try {
          const response = await fetch(`/api/v1/auth/${mode}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          });
          if (response.ok) {
            window.location.replace('/');
            return;
          }
          const error = await response.json().catch(() => null);
          setNotice(notice, error?.message || 'Вход сейчас недоступен.');
        } catch {
          setNotice(notice, 'Не удалось связаться с сервером.');
        } finally {
          button.disabled = false;
        }
      };
    }

    initSlideshow();
  });
})();