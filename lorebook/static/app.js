const $ = id => document.getElementById(id);
const anime = f => document.startViewTransition && !matchMedia('(prefers-reduced-motion: reduce)').matches
  ? document.startViewTransition(f) : f();

/* ---------- Envoi : choisir ou déposer, le reste est automatique ---------- */
const envoi = $('envoi'), attente = [];
const bilan = { ajoutee: 0, redatee: 0, doublon: 0, sansDate: 0, echec: 0, total: 0 };
let actifs = 0, lectures = 0; // dossiers déposés encore en cours de lecture

const fini = () => bilan.ajoutee + bilan.redatee + bilan.doublon + bilan.echec;

function resume() {
  const b = [];
  if (bilan.ajoutee) b.push(`${bilan.ajoutee} ajoutée${bilan.ajoutee > 1 ? 's' : ''}`);
  if (bilan.redatee) b.push(`${bilan.redatee} mieux datée${bilan.redatee > 1 ? 's' : ''}`);
  if (bilan.doublon) b.push(`${bilan.doublon} déjà là`);
  if (bilan.sansDate) b.push(`${bilan.sansDate} sans date`);
  if (bilan.echec) b.push(`${bilan.echec} refusée${bilan.echec > 1 ? 's' : ''}`);
  return b.join(', ');
}

function afficher() {
  const n = fini(), encours = n < bilan.total;
  envoi.hidden = false;
  $('barre').max = bilan.total;
  $('barre').value = n;
  $('barre').hidden = !encours;
  $('bilan').textContent = encours ? `Envoi, ${n} sur ${bilan.total}` : resume();
  $('envoi-fermer').hidden = encours;
  if (encours || lectures || bilan.echec) return; // avec un refus, on laisse le temps de le lire
  sessionStorage.setItem('bilan', resume());
  location.reload();
}

// Heure locale de l'ami : à 0 h 30, l'heure universelle donnerait la veille.
const heureLocale = ms => {
  const d = new Date(ms);
  return new Date(ms - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
};

async function envoyer(fichier) {
  let erreur;
  try {
    const corps = new FormData();
    corps.append('image', fichier);
    corps.append('modifie', heureLocale(fichier.lastModified));
    const r = await fetch('/captures', { method: 'POST', body: corps });
    if (r.status === 401) throw new Error('Reconnecte-toi puis renvoie-la.');
    const j = await r.json().catch(() => ({}));
    if (r.ok && ['ajoutee', 'redatee', 'doublon'].includes(j.statut)) {
      bilan[j.statut]++;
      if (j.statut === 'ajoutee' && !j.datee) bilan.sansDate++;
      return;
    }
    erreur = j.erreur || `Erreur ${r.status}.`;
  } catch (e) {
    erreur = e instanceof TypeError ? 'Connexion perdue, renvoie-la.' : e.message;
  }
  rater(fichier.name, erreur);
}

function rater(nom, erreur) {
  bilan.echec++;
  $('echecs').append(Object.assign(document.createElement('li'), { textContent: `${nom} : ${erreur}` }));
}

function avancer() {
  while (actifs < 3 && attente.length) {
    actifs++;
    envoyer(attente.shift()).finally(() => { actifs--; afficher(); avancer(); });
  }
}

function ajouter(fichiers) {
  const images = fichiers.filter(f => f.type.startsWith('image/') || /\.(png|jpe?g|webp|hei[cf]|avif)$/i.test(f.name));
  if (!images.length) return;
  bilan.total += images.length;
  attente.push(...images);
  afficher();
  avancer();
}

// Un dossier déposé est parcouru en entier. Un élément illisible est signalé, le reste part.
async function parcourir(entree) {
  try {
    if (entree.isFile) return [await new Promise((ok, non) => entree.file(ok, non))];
    const lecteur = entree.createReader(), tout = [];
    for (let lot; (lot = await new Promise((ok, non) => lecteur.readEntries(ok, non))).length;) tout.push(...lot);
    return (await Promise.all(tout.map(parcourir))).flat();
  } catch {
    bilan.total++;
    rater(entree.name, 'illisible sur ton appareil.');
    return [];
  }
}

if (envoi) {
  $('ajouter').onclick = () => $('fichiers').click();
  $('fichiers').onchange = e => { ajouter([...e.target.files]); e.target.value = ''; };
  $('envoi-fermer').onclick = () => location.reload();
  addEventListener('beforeunload', e => { if (fini() < bilan.total) e.preventDefault(); });
  let survol = 0;
  const zone = oui => { $('depot').hidden = !oui; };
  addEventListener('dragenter', e => { if (e.dataTransfer?.types.includes('Files')) { survol++; zone(true); } });
  addEventListener('dragleave', () => { if (survol && !--survol) zone(false); });
  addEventListener('dragover', e => e.preventDefault());
  addEventListener('drop', async e => {
    e.preventDefault(); survol = 0; zone(false);
    const simples = [...e.dataTransfer.files];
    const entrees = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry?.()).filter(Boolean);
    lectures++;
    const trouves = entrees.length ? (await Promise.all(entrees.map(parcourir))).flat() : simples;
    lectures--;
    ajouter(trouves);
    if (bilan.total) afficher();
  });
  const dernier = sessionStorage.getItem('bilan');
  if (dernier) {
    sessionStorage.removeItem('bilan');
    $('bilan').textContent = dernier;
    $('barre').hidden = true;
    envoi.hidden = false;
    setTimeout(() => { if (!bilan.total) envoi.hidden = true; }, 6000);
  }
}

/* ---------- Grille serrée : une case fait 1 px, chaque capture en occupe sa hauteur ---------- */
const grilles = [...document.querySelectorAll('.grille:not(.classement)')];
function serrer() {
  grilles.forEach(g => g.classList.add('serree'));
  const cases = grilles.flatMap(g => [...g.children]), marge = innerWidth > 760 ? 26 : 20;
  // Tout lire puis tout écrire : le navigateur ne recalcule la page qu'une fois.
  const hauteurs = cases.map(c => c.offsetHeight);
  cases.forEach((c, i) => { c.style.gridRowEnd = `span ${hauteurs[i] + marge}`; });
}
if (grilles.length) {
  let largeur = innerWidth;
  serrer();
  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  document.fonts.ready.then(serrer);
  addEventListener('resize', () => { if (innerWidth !== largeur) { largeur = innerWidth; serrer(); } });
}

/* ---------- Visionneuse : l'adresse (#c12) dit ce qui est ouvert ---------- */
const vue = $('vue'), liens = vue ? [...document.querySelectorAll('.capture')] : [];
let ici = -1, ouverteIci = false, enOuverture = false;

// Remplit le panneau, sans perdre le commentaire en cours ni la place du clavier.
function poser(i, html) {
  if (i !== ici) return; // on est déjà passé à une autre capture
  const p = $('panneau'), brouillon = p.querySelector('textarea')?.value;
  const actif = p.contains(document.activeElement) && document.activeElement.closest('form')?.action;
  const ouverts = [...p.querySelectorAll('details')].map(d => d.open);
  p.innerHTML = html;
  if (brouillon) p.querySelector('textarea').value = brouillon;
  p.querySelectorAll('details').forEach((d, k) => { d.open = !!ouverts[k]; });
  if (actif) [...p.querySelectorAll('form')].find(f => f.action === actif)?.querySelector('button, textarea').focus();
  const n = +p.querySelector('.gestes').dataset.rts;
  liens[i].querySelector('.rts').textContent = n ? `${n} RT` : '';
}

let tour = 0, file = Promise.resolve();

async function panneau(i, url, options) {
  const t = ++tour;
  try {
    const r = await fetch(url, options);
    if (r.redirected || r.status === 401) return location.reload(); // session finie : page de connexion
    if (!r.ok) throw new Error();
    const html = await r.text();
    if (t === tour) poser(i, html); // une réponse plus récente arrive : celle-ci est périmée
    return true;
  } catch {
    if (i !== ici) return false;
    $('panneau').querySelector('.erreur')?.remove();
    $('panneau').prepend(Object.assign(document.createElement('p'), { className: 'erreur', role: 'alert', textContent: 'Ça n\'a pas marché, réessaie.' }));
    return false;
  }
}

function montrer(i) {
  const a = liens[i], d = a.dataset;
  ici = i;
  document.querySelector('.cadre').classList.remove('zoom');
  // Remplacer l'élément évite de voir l'ancienne capture pendant le chargement.
  const img = Object.assign(new Image(+d.l, +d.h), { id: 'vue-image', src: a.href, alt: `Capture, ${d.date}` });
  $('vue-image').replaceWith(img);
  $('vue-date').textContent = d.date;
  $('panneau').replaceChildren();
  panneau(i, `/captures/${d.id}`);
  vue.querySelector('[data-pas="-1"]').disabled = i === 0;
  vue.querySelector('[data-pas="1"]').disabled = i === liens.length - 1;
  if (!vue.open) vue.showModal();
  for (const v of [i + 1, i - 1]) if (liens[v]) new Image().src = liens[v].href;
}

function suivreAdresse() {
  const i = liens.findIndex(a => '#' + a.id === location.hash);
  if (i >= 0) return i !== ici || !vue.open ? montrer(i) : undefined;
  if (vue.open) vue.close();
}

function pas(k) {
  const a = liens[ici + k];
  if (!a) return;
  history.replaceState(null, '', '#' + a.id);
  montrer(ici + k);
}

if (vue) {
  document.querySelector('main').addEventListener('click', e => {
    const a = e.target.closest('.capture');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    if (vue.open || enOuverture) return; // double clic
    enOuverture = true;
    const image = a.firstChild;
    image.style.viewTransitionName = 'capture';
    const t = anime(() => {
      image.style.viewTransitionName = '';
      history.pushState(null, '', '#' + a.id);
      montrer(liens.indexOf(a));
      ouverteIci = true;
      enOuverture = false;
    });
    t?.ready?.catch(() => {}); // transition sautée (clic rapide) : sans gravité
  });
  const fermer = () => {
    if (!vue.open) return;
    const retour = ouverteIci;
    ouverteIci = false; // un double Échap ne recule qu'une fois
    if (retour) history.back(); else { history.replaceState(null, '', location.pathname + location.search); suivreAdresse(); }
  };
  vue.querySelector('.fermer').onclick = fermer;
  vue.oncancel = e => { e.preventDefault(); fermer(); };
  vue.onclose = () => {
    const a = liens[ici];
    ouverteIci = false;
    ici = -1;
    a?.scrollIntoView({ block: 'nearest' });
    a?.focus({ preventScroll: true });
  };
  addEventListener('popstate', suivreAdresse);
  addEventListener('hashchange', suivreAdresse);
  vue.querySelectorAll('.aller').forEach(b => { b.onclick = () => pas(+b.dataset.pas); });
  document.addEventListener('keydown', e => {
    if (!vue.open) return;
    if (e.target.matches('.ecrire textarea') && e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      e.target.form.requestSubmit();
    }
    if (e.target.matches('select, input, textarea')) return;
    if (e.key === 'ArrowRight') pas(1);
    if (e.key === 'ArrowLeft') pas(-1);
  });
  vue.addEventListener('submit', e => {
    const f = e.target;
    if (f.id === 'vue-supprimer' && !confirm('Supprimer cette capture pour tout le monde ? C\'est définitif.')) e.preventDefault();
    if (!('vif' in f.dataset)) return;
    e.preventDefault();
    if (f.dataset.parti) return;
    f.dataset.parti = 1;
    const texte = f.querySelector('textarea'), corps = new FormData(f), i = ici, mots = texte?.value;
    if (texte) texte.value = '';
    // L'une après l'autre : la dernière réponse montre toutes les actions.
    file = file.then(() => panneau(i, f.action, { method: 'POST', body: corps })).then(ok => {
      if (ok) return;
      delete f.dataset.parti;
      const champ = i === ici && $('panneau').querySelector('textarea');
      if (texte && champ && !champ.value) champ.value = mots;
    });
  });
  const cadre = vue.querySelector('.cadre');
  cadre.onclick = e => { if (e.target.id === 'vue-image') cadre.classList.toggle('zoom'); };
  let x = null, y;
  cadre.ontouchstart = e => { [x, y] = e.touches.length === 1 && !cadre.classList.contains('zoom') ? [e.touches[0].clientX, e.touches[0].clientY] : [null]; };
  cadre.ontouchend = e => {
    if (x === null || visualViewport.scale > 1.05) return;
    const dx = e.changedTouches[0].clientX - x, dy = e.changedTouches[0].clientY - y;
    if (Math.abs(dx) > 60 && Math.abs(dx) > 2 * Math.abs(dy)) pas(dx < 0 ? 1 : -1);
  };
  suivreAdresse();
}

/* ---------- Rangée des amis : à la souris, on la tire comme au doigt ---------- */
const rangee = document.querySelector('.tri .amis');
if (rangee) {
  // Choisir un ami recharge la page : la rangée reste où elle était.
  rangee.scrollLeft = sessionStorage.getItem('rangee') || 0;
  addEventListener('pagehide', () => sessionStorage.setItem('rangee', rangee.scrollLeft));
  let x, depart, tire = false;
  rangee.ondragstart = e => e.preventDefault(); // sinon le navigateur emporte le lien ou la photo
  rangee.onpointerdown = e => { tire = false; x = e.pointerType === 'mouse' && e.button === 0 ? e.clientX : null; depart = rangee.scrollLeft; };
  rangee.onpointermove = e => {
    if (x == null || !(e.buttons & 1)) return;
    // Sous 6 px c'est un clic ; capturer plus tôt empêcherait le lien de s'ouvrir.
    if (!tire && Math.abs(e.clientX - x) > 6) { tire = true; rangee.setPointerCapture(e.pointerId); }
    if (tire) rangee.scrollLeft = depart + x - e.clientX;
  };
  rangee.onpointerup = rangee.onpointercancel = () => { x = null; setTimeout(() => { tire = false; }); };
  rangee.addEventListener('click', e => { if (tire) e.preventDefault(); }, true);
}

/* ---------- Frise des années ---------- */
const frise = $('frise');
if (frise) {
  const sections = [...document.querySelectorAll('section[data-annee]')];
  const bulle = document.createElement('u');
  const nomMois = new Intl.DateTimeFormat('fr', { month: 'long', timeZone: 'UTC' });
  let reperes = [], minuteur;
  const haut = s => s.getBoundingClientRect().top + scrollY;
  const placer = () => {
    const h = frise.clientHeight, total = Math.max(1, document.documentElement.scrollHeight - innerHeight);
    // Espacement minimal de 24 px, puis on remonte ce qui dépasse en bas.
    const y = sections.map(s => Math.min(1, haut(s) / total) * h);
    y.forEach((v, i) => { if (i) y[i] = Math.max(v, y[i - 1] + 24); });
    for (let i = y.length - 1, max = h; i >= 0; i--, max -= 24) y[i] = Math.min(y[i], max);
    reperes = sections.map((s, i) => {
      const e = Object.assign(document.createElement('i'), { textContent: s.dataset.annee });
      e.style.top = y[i] + 'px';
      return { s, e, y: y[i] };
    });
    frise.replaceChildren(...reperes.map(r => r.e), bulle);
    suivre();
  };
  const suivre = () => {
    let r = reperes[0];
    for (const x of reperes) if (x.s.getBoundingClientRect().top < 160) r = x;
    reperes.forEach(x => x.e.classList.toggle('ici', x === r));
    const a = [...r.s.querySelectorAll('.capture')].find(x => x.getBoundingClientRect().bottom > 120);
    const mois = a?.dataset.mois;
    bulle.textContent = `${mois ? nomMois.format(Date.UTC(2020, mois - 1)) : ''} ${r.s.dataset.annee}`;
  };
  const viser = e => {
    const y = Math.max(0, Math.min(frise.clientHeight, e.clientY - frise.getBoundingClientRect().top));
    let i = 0;
    reperes.forEach((r, k) => { if (y >= r.y - 9) i = k; });
    const r = reperes[i], fin = reperes[i + 1]?.y ?? frise.clientHeight;
    const part = Math.max(0, Math.min(1, (y - r.y - 9) / Math.max(1, fin - r.y - 18)));
    scrollTo({ top: haut(r.s) - 56 + part * Math.max(0, r.s.offsetHeight - innerHeight / 2), behavior: 'instant' });
    bulle.style.top = y + 'px';
  };
  frise.onpointerdown = e => { frise.setPointerCapture(e.pointerId); frise.classList.add('glisse'); viser(e); };
  frise.onpointermove = e => { if (frise.classList.contains('glisse')) viser(e); };
  frise.onpointerup = frise.onpointercancel = () => frise.classList.remove('glisse');
  addEventListener('scroll', () => {
    suivre();
    frise.classList.add('visible');
    clearTimeout(minuteur);
    minuteur = setTimeout(() => frise.classList.remove('visible'), 1400);
  }, { passive: true });
  addEventListener('resize', placer);
  placer();
}

$('lien')?.select();
document.querySelectorAll('[data-envoi]').forEach(e => { e.onchange = () => e.files.length && e.form.submit(); });
// Renommer : valider en quittant le champ, comme avec Entrée.
document.querySelectorAll('.nom input').forEach(e => {
  e.onchange = () => { if (e.value.trim()) e.form.requestSubmit(); else e.form.reset(); };
  e.onkeydown = k => {
    if (k.key === 'Escape') { e.form.reset(); e.blur(); }
    if (k.key === 'Enter' && !k.isComposing) { k.preventDefault(); e.blur(); } // une seule validation
  };
});
document.querySelectorAll('[data-confirme]').forEach(f => {
  f.onsubmit = e => { if (!confirm(f.dataset.confirme)) { e.preventDefault(); f.reset(); } };
});
document.querySelectorAll('[data-auto]').forEach(e => { e.onchange = () => e.form.submit(); });
