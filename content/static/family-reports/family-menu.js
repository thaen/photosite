// Shared by the private family sites. Keep one source in Factory and serve a
// local copy on each host so the menu never depends on a cross-site request.
(() => {
  if (!globalThis.customElements || customElements.get('family-menu') ||
      !HTMLElement.prototype.showPopover || !CSSStyleSheet.prototype.replaceSync) return;

  const home = 'https://tabby.troubles-roll-by.net/';
  const games = 'https://games.troubles-roll-by.net/games/';
  const apps = [
    ['home', 'Family home', home, 'M3 11 12 3l9 8M5 9v12h5v-7h4v7h5V9'],
    ['tally', 'Tally', 'https://troubles-roll-by.net/', 'M9 5H5v16h14V5h-4M9 3h6v4H9zM8 13l3 3 5-5'],
    ['photos', 'Photos', 'https://photos.troubles-roll-by.net/', 'M3 7h4l2-3h6l2 3h4v13H3zM16 13a4 4 0 1 1-8 0 4 4 0 0 1 8 0'],
    ['games', 'Games', games, 'M7 6h10q3 0 4 6l1 5q0 5-6-1H8q-6 6-6 1l1-5q1-6 4-6M6 11h4M8 9v4m7-1h.1m2-2h.1'],
    ['tabby', 'Tabby', home + 'tabby/', 'M15 6q-5-1-6 4l-4 2q-5 4-1 8t8-1l2-4q5-1 4-6M12 10l7-8 3 3-8 7M7 16l2 2'],
    ['midi', 'MIDI', home + 'midi/', 'M2 5h20v14H2zM7 5v14m5-14v14m5-14v14M6 5h2v8H6zm10 0h2v8h-2z'],
    ['adhd', 'ADHD Log', home + 'adhd/', 'M5 3h15v18H5zM9 3v18m3-13h5m-5 4h5m-5 4h3M3 7h3m-3 5h3m-3 5h3'],
  ];
  const icon = d => `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${d}"/></svg>`;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
    :host { display:inline-flex; flex:none; vertical-align:middle; width:var(--family-menu-size,44px); height:var(--family-menu-size,44px); }
    * { box-sizing:border-box }
    button,a { color:inherit; font:inherit; text-decoration:none; cursor:pointer; touch-action:manipulation }
    button { border:0; padding:0; background:none }
    :focus-visible { outline:3px solid #167fa1; outline-offset:-3px }
    #open { display:grid; place-items:center; width:var(--family-menu-size,44px); height:var(--family-menu-size,44px); border-radius:15px;
      background:#073e50; color:#fff5db; border:1px solid #fff7dc9c; box-shadow:0 1px 3px #04283333 }
    #open svg { width:23px; height:23px; fill:currentColor; stroke:none }
    #open:hover, #open[aria-expanded=true] { background:#13566a }
    #open:focus-visible { outline-color:#ffcb65; outline-offset:-5px }
    nav { position:fixed; inset:auto; margin:0; top:var(--top); right:var(--right);
      width:min(276px,calc(100vw - 20px)); max-height:calc(100dvh - var(--top) - max(10px,env(safe-area-inset-bottom)));
      padding:8px; overflow:auto; overscroll-behavior:contain; color-scheme:light;
      color:#113c48; background:#fffdf6; border:1px solid #123e5026; border-radius:20px;
      box-shadow:0 12px 46px #04293738,0 2px 8px #0927331a;
      font:600 16px/1.3 system-ui,sans-serif; letter-spacing:normal; text-transform:none; text-align:left }
    header,a,#report { display:flex; align-items:center; gap:13px; padding:0 13px; min-height:46px; width:100%; border-radius:12px }
    header { font:bold 20px/1.2 Georgia,serif; letter-spacing:-.6px; gap:10px; padding-bottom:3px }
    header svg { color:#c8731a; fill:#ffca68; stroke-width:1.35 }
    svg { flex:none; width:21px; height:21px; fill:none; stroke:currentColor; stroke-width:1.85;
      stroke-linecap:round; stroke-linejoin:round }
    a[aria-current] { background:#deefe9; color:#095749 }
    a[aria-current] svg:last-child { margin-left:auto; width:18px }
    a:hover, #report:hover { background:#edf1ed }
    hr { margin:7px 9px; border:none; border-top:1px solid #153c4726 }
    #report { color:#99421f }
    @media(max-height:500px) { header { display:none } }
    @media(forced-colors:active) { #open,a[aria-current] { border:2px solid ButtonText } }
  `);

  class FamilyMenu extends HTMLElement {
    connectedCallback() {
      if (this.shadowRoot) return;
      const root = this.attachShadow({mode:'open'});
      root.adoptedStyleSheets = [sheet];
      const current = this.getAttribute('app');
      // Browser games and saves are host-specific, including the legacy apex mount.
      const localGames = location.origin === new URL(home).origin || current === 'games';
      const links = apps.map(([id, label, url, path]) => {
        if (id === 'games' && localGames) url = new URL('/games/', location.origin).href;
        const active = id === current;
        return `<a href="${url}" referrerpolicy="no-referrer" rel="noopener noreferrer"
          ${this.hasAttribute('keep-page') ? 'target="_blank"' : ''} ${active ? 'aria-current="location"' : ''}>
          ${icon(path)}${label}${active ? icon('M4 12l5 5L20 6') : ''}</a>`;
      });
      root.innerHTML = `
        <button type="button" id="open" popovertarget="apps" aria-controls="apps"
          aria-expanded="false" aria-label="Family menu" title="Family menu">
          <svg aria-hidden="true" viewBox="0 0 24 24">
            <rect x="2" y="2" width="8.5" height="8.5" rx="2.5"/>
            <rect x="13.5" y="2" width="8.5" height="8.5" rx="2.5" fill="#ffc45c"/>
            <rect x="2" y="13.5" width="8.5" height="8.5" rx="2.5"/>
            <rect x="13.5" y="13.5" width="8.5" height="8.5" rx="2.5"/>
          </svg>
        </button>
        <nav id="apps" popover="auto" aria-label="Family apps">
          <header>${icon('M3 15h18M6 15a6 6 0 0 1 12 0M12 3v3M3.5 6.5l2 2m13 0 2-2M6 18h12m-9 3h6')}Troubles Roll By</header>
          ${links.join('')}
          <hr>
          <button type="button" id="report" aria-haspopup="dialog">${icon('M8 9h8v7a4 4 0 0 1-8 0zM9 9V7a3 3 0 0 1 6 0v2M9 5 7 3m8 2 2-2M4 8l4 3m8 0 4-3M3 14h5m8 0h5M5 20l3-3m8 0 3 3M12 11v8')}Report bug</button>
        </nav>`;
      const button = root.querySelector('#open');
      const panel = root.querySelector('nav');
      const position = () => {
        const box = button.getBoundingClientRect();
        panel.style.setProperty('--top', Math.max(8, Math.min(box.bottom + 7, innerHeight - 180)) + 'px');
        panel.style.setProperty('--right', Math.max(10, Math.min(innerWidth - box.right, innerWidth - 286)) + 'px');
      };
      panel.addEventListener('beforetoggle', event => {
        const open = event.newState === 'open';
        button.setAttribute('aria-expanded', String(open));
        if (open) {
          position();
          window.addEventListener('resize', position);
        } else window.removeEventListener('resize', position);
      });
      this.cleanup = () => window.removeEventListener('resize', position);
      // Keep game shortcuts and editor hotkeys out of the disclosure.
      for (const type of ['keydown','keyup','click']) root.addEventListener(type, event => event.stopPropagation());
      root.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || !panel.matches(':popover-open')) return;
        // Native light dismissal can leave keyboard focus on the document
        // when the active link is inside a shadow tree.
        event.preventDefault();
        panel.hidePopover();
        button.focus({preventScroll:true});
      });
      panel.addEventListener('click', event => {
        if (event.target.closest('a')) panel.hidePopover();
      });
      root.querySelector('#report').addEventListener('click', () => {
        panel.hidePopover();
        button.focus({preventScroll:true});
        // Unslotted native button preserves each app's original snapshot and
        // event handlers. It also remains usable if the menu cannot load.
        if (this.reportAction) this.reportAction();
        else this.querySelector('button').click();
      });
    }

    dismiss() {
      const panel = this.shadowRoot.querySelector('nav');
      if (panel.matches(':popover-open')) panel.hidePopover();
    }

    disconnectedCallback() {
      this.cleanup?.();
    }
  }
  customElements.define('family-menu', FamilyMenu);
})();
