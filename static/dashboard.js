const drawer = document.querySelector('#drawer');
const feedback = document.querySelector('#feedback');
let openerPath;
document.body.addEventListener('htmx:afterSwap', event => {
  if (event.detail.target.id === 'drawer-content' && !drawer.open) {
    openerPath = event.detail.requestConfig.path;
    drawer.showModal();
  }
});
drawer.addEventListener('close', () => {
  document.querySelector(`.ticket-link[href="${CSS.escape(openerPath || '')}"]`)?.focus();
});
drawer.addEventListener('click', event => {
  if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
});
document.body.addEventListener('htmx:beforeSwap', event => {
  if (new URL(event.detail.xhr.responseURL, location.href).pathname === '/login') {
    event.detail.shouldSwap = false;
    location.assign('/login');
  }
});
for (const name of ['htmx:responseError','htmx:sendError']) {
  document.body.addEventListener(name, () => {
    feedback.textContent = 'Falha ao atualizar. Verifique a conexão e tente novamente.';
    feedback.hidden = false;
  });
}
document.body.addEventListener('htmx:afterRequest', event => {
  if (event.detail.successful) feedback.hidden = true;
});
