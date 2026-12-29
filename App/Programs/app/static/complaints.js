// Every page works without this file. With it, evidence opens beside the place where you are, and lists stay up to date.
let opener = null;

// The page as it came from the app. staff.js runs after this and gives the lists their form for a phone
let last = document.querySelector('main').innerHTML;

// The same as in staff.js, for lists that arrive later: each cell gets the name of its column, which a phone shows in front of it
function stack() {
  document.querySelectorAll('table.list:not(.stack):not(.short)').forEach(table => {
    const names = [...table.querySelectorAll('thead th')].map(one => one.textContent);
    table.querySelectorAll('tbody tr').forEach(row => [...row.cells].forEach((cell, at) => {
      if (!cell.textContent.trim() && !cell.children.length) { cell.textContent = ''; return; }
      const box = document.createElement('div');
      box.append(...cell.childNodes);
      cell.append(box);
      cell.dataset.name = names[at] || '';
    }));
    table.classList.add('stack');
  });
}

function show(article, link) {
  document.querySelectorAll('.panel article').forEach(other => other.classList.toggle('shown', other === article));
  opener = link;
  document.body.classList.toggle('reading', !!article);
  if (link) link.scrollIntoView({block: 'nearest'});
  if (article) article.focus({preventScroll: true});
}

function close() {
  const back = opener;
  show(null, null);
  if (back) back.focus();
}

document.addEventListener('click', event => {
  const link = event.target.closest('a.evidence');
  if (link) {
    event.preventDefault();
    show(document.getElementById(link.hash.slice(1)), link);
  } else if (event.target.closest('.close') && opener) {
    event.preventDefault();
    close();
  }
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && opener) close();
});

// The browser's own print window makes the PDF, so this also works without the internet
document.addEventListener('click', event => {
  if (event.target.closest('[data-print]')) print();
});

// The model needs a few seconds for an answer in the chat
document.addEventListener('submit', event => {
  const busy = event.target.querySelector('.busy');
  if (!busy) return;
  busy.textContent = 'Reading your message. This can take a few seconds.';
  event.target.querySelector('button').disabled = true;
});
addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

// New messages and alerts appear by themselves, and never while a person is typing or reading evidence
const fresh = document.body.dataset.fresh;
if (fresh) setInterval(async () => {
  const active = document.activeElement;
  if (opener || document.hidden || active.matches('input, textarea, select')) return;
  try {
    const got = await fetch(fresh);
    if (got.redirected) return location.assign(got.url);  // the person was signed out
    if (!got.ok) return;
    const now = document.querySelector('main'), next = new DOMParser().parseFromString(await got.text(), 'text/html').querySelector('main');
    if (opener || document.activeElement !== active) return;
    if (next.innerHTML === last) return;
    last = next.innerHTML;
    const place = [...now.querySelectorAll('a, button, summary')].indexOf(active), address = active.getAttribute('href');
    const open = [...now.querySelectorAll('details')].map(one => one.open);
    now.replaceChildren(...next.childNodes);
    stack();
    now.querySelectorAll('details').forEach((one, i) => { one.open = open[i] || false; });
    const same = address ? now.querySelector(`a[href="${CSS.escape(address)}"]`) : now.querySelectorAll('a, button, summary')[place];
    if (place >= 0 && same) same.focus({preventScroll: true});
  } catch (error) { /* the app is closed: the page stays as it is */ }
}, 10000);
