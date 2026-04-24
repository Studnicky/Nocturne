'use strict';

const REPO = 'https://github.com/Studnicky/Nocturne';
const ISSUES_URL = REPO + '/issues';

function initSidebar(tocItems, activePage) {
  const tocHtml = (tocItems || []).map(({ href, label }) =>
    `<li><a href="${href}">${label}</a></li>`
  ).join('\n          ');

  const pages = [
    { href: 'index.html',        label: 'Overview' },
    { href: 'architecture.html', label: 'Architecture' },
    { href: 'streaming.html',    label: 'Design §A. Streaming' },
    { href: 'quality.html',      label: 'Design §B. Quality' },
    { href: 'scaling.html',      label: 'Design §C. Scaling' },
    { href: 'cost.html',         label: 'Design §D. Cost' },
    { href: 'roadmap.html',      label: 'Roadmap' },
    { href: 'code-map.html',     label: 'Code Map' },
    { href: REPO,                label: 'GitHub ↗' },
    { href: ISSUES_URL,          label: 'Issues ↗' },
  ];

  const pagesHtml = pages.map(({ href, label }) => {
    const isActive = href === activePage;
    return `<li><a href="${href}" class="${isActive ? 'active' : ''}">${label}</a></li>`;
  }).join('\n          ');

  const placeholder = document.getElementById('sidebar-placeholder');
  if (!placeholder) return;

  placeholder.innerHTML = `
    <h1><a href="index.html">Nocturne</a></h1>
    <p class="tagline">Two-agent conversational city-visit planner.</p>
    <span class="badge">LangGraph · Oxigraph · FastAPI</span>

    <a class="repo-btn" href="${REPO}">View on GitHub</a>

    ${tocItems && tocItems.length ? `
      <span class="toc-label">On this page</span>
      <ul class="toc">
        ${tocHtml}
      </ul>
    ` : ''}

    <span class="pages-label">Pages</span>
    <ul class="page-links">
      ${pagesHtml}
    </ul>
  `;
}
