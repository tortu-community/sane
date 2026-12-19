# sane.build

The public page for Sane: what it is, with links to the code and the live
demo, plus a how-to for running AI locally. Static HTML pages and one stylesheet; no build step, no scripts, no
outside requests (fonts are the visitor's own system fonts).

| file | what it is |
|------|------------|
| `public/` | the site: `index.html`, `local-ai/index.html` (how to run a model on your own computer; `sane init` links to it), `styles.css`, `404.html`, logo images |
| `nginx.conf` | static nginx config, with the same security headers as Traefik |
| `compose.yml` | how Blackbird serves it: nginx behind Traefik at `sane.build` |

## Look at it locally

```bash
cd site/public && python3 -m http.server 8000   # then open http://localhost:8000
```

## Accessibility

WCAG 2.1 AA is the gate and AAA the goal. Every text colour pair in
`styles.css` clears 7:1 in both light and dark (AAA), focus rings are
visible, there's a skip link, and motion respects `prefers-reduced-motion`.

## Deploy

Deploys go through an ops pull request in `78V-ops/ops-hosted`,
which Doug merges and Blackbird runs. That PR copies this folder to
`/srv/sites/sane.build/site/` on the droplet and runs
`docker compose -p sanesite up -d` there, then checks
`curl -fsS https://sane.build/health`.

DNS (Cloudflare, DNS only, grey cloud): an `A` record for `sane.build`
pointing at the droplet's reserved IP, and `www.sane.build` pointing at
the same place (a CNAME to `sane.build` is fine). Traefik needs both in
place before the first start, or it can't get the certificates; a proxied
(orange cloud) `www` breaks the HTTP-01 challenge. `www.sane.build`
answers with a permanent redirect to `https://sane.build`, path kept.

The demo link points at `demo.sane.build`. Change it in `public/index.html`
(two places) if the demo moves.
