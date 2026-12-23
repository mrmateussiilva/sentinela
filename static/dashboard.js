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
  const links = document.querySelectorAll(`a[hx-target="#drawer-content"][href="${CSS.escape(openerPath || '')}"]`);
  [...links].find(link => link.getClientRects().length)?.focus();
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

const sidebar = document.querySelector('#sidebar');
const mobileNav = document.querySelector('#mobile-nav');
const mobileTrigger = document.querySelector('.mobile-trigger');
const railToggle = document.querySelector('.rail-toggle');
const mobileWidth = matchMedia('(max-width: 639px)');
const compactWidth = matchMedia('(max-width: 1023px)');

function setCompact(compact) {
  document.body.classList.toggle('compact', compact);
  railToggle.setAttribute('aria-expanded', String(!compact));
  const label = mobileWidth.matches ? 'Fechar navegação' : compact ? 'Expandir navegação' : 'Recolher navegação';
  railToggle.setAttribute('aria-label', label);
  railToggle.title = label;
  railToggle.querySelector('use').setAttribute('href', '/static/vendor/lucide.svg#' +
    (mobileWidth.matches ? 'x' : compact ? 'panel-left-open' : 'panel-left-close'));
}
function layoutNavigation() {
  mobileNav.close();
  if (mobileWidth.matches) mobileNav.append(sidebar);
  else mobileNav.before(sidebar);
  setCompact(compactWidth.matches && !mobileWidth.matches);
}
layoutNavigation();
mobileWidth.addEventListener('change', layoutNavigation);
compactWidth.addEventListener('change', layoutNavigation);
railToggle.addEventListener('click', () => {
  if (mobileNav.open) mobileNav.close();
  else setCompact(!document.body.classList.contains('compact'));
});
mobileTrigger.addEventListener('click', () => {
  mobileNav.showModal();
  mobileTrigger.setAttribute('aria-expanded', 'true');
});
mobileNav.addEventListener('close', () => mobileTrigger.setAttribute('aria-expanded','false'));
mobileNav.addEventListener('click', event => {
  if (event.target === mobileNav && event.clientX >= mobileNav.offsetWidth) mobileNav.close();
});

document.querySelector('[data-dialog="new-connection"]')?.addEventListener('click', () => {
  document.querySelector('#new-connection').showModal();
});
for (const trigger of document.querySelectorAll('[popovertarget]')) {
  const menu = trigger.popoverTargetElement;
  menu.addEventListener('toggle', () => {
    if (!menu.matches(':popover-open')) return;
    const rect = trigger.getBoundingClientRect();
    menu.style.left = Math.max(8, rect.right - menu.offsetWidth) + 'px';
    menu.style.top = (rect.bottom + menu.offsetHeight < innerHeight - 8 ?
      rect.bottom : Math.max(8, rect.top - menu.offsetHeight)) + 'px';
  });
}
document.body.addEventListener('htmx:beforeSwap', event => {
  if (event.detail.target.id !== 'qr-body') return;
  const url = new URL(event.detail.xhr.responseURL, location.href);
  if (url.pathname === '/connections') {
    event.detail.shouldSwap = false;
    location.assign(url.href);
  }
});
document.body.addEventListener('htmx:afterSwap', event => {
  if (event.detail.target.id !== 'qr-body') return;
  document.querySelector('#new-connection').close();
  document.querySelector('.action-menu:popover-open')?.hidePopover();
  document.querySelector('#qr-dialog').showModal();
});
document.querySelector('#qr-dialog')?.addEventListener('close', () => location.reload());

const boardFilters = document.querySelector('.board-filters');
if (boardFilters) {
  function layoutFilters() {
    const active = [...new URLSearchParams(location.search).values()].some(Boolean);
    boardFilters.open = !mobileWidth.matches || active;
  }
  layoutFilters();
  mobileWidth.addEventListener('change', layoutFilters);
}

const viewButtons = document.querySelectorAll('[data-mode]');
function selectBoardView(mode) {
  document.body.classList.toggle('kanban', mode === 'kanban');
  for (const button of viewButtons) button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
}
if (viewButtons.length) {
  try { selectBoardView(localStorage.getItem('sentinela.queueView') || 'list'); } catch { selectBoardView('list'); }
  for (const button of viewButtons) button.addEventListener('click', () => {
    selectBoardView(button.dataset.mode);
    try { localStorage.setItem('sentinela.queueView', button.dataset.mode); } catch { /* Storage disabled. */ }
  });
}
