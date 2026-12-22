'use strict';


function visibleImages(searchURL, external) {
  const restricted = /(?:^|\/)(?:account|admin|wp-admin|private|secure|checkout|login|sign-?in|logout|oauth|auth|captcha|challenge|verify|verification|cdn-cgi|blocked|forbidden)(?:[/.?_-]|$)/i;
  const sensitive = /(?:token|secret|signature|session|credential|password|signed|access.?key|auth|captcha|challenge|policy|expires|^sig$|^code$|^key$|^jwt$|^x-amz-|^x-goog-)/i;
  function publicURL(value) {
    try {
      const u = new URL(value);
      if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password || u.port) return null;
      if (!u.hostname.includes('.') || /^\d+(?:\.\d+){3}$/.test(u.hostname) || u.hostname.includes(':')) return null;
      if (/\.(?:localhost|local|internal|lan|home|onion)$/i.test(u.hostname)) return null;
      if (restricted.test(decodeURIComponent(u.pathname)) || [...u.searchParams.keys()].some(k=>sensitive.test(k))) return null;
      u.hash = '';
      return u.href.length <= 4096 ? u : null;
    } catch { return null; }
  }
  const host=u=>u.hostname.toLowerCase().replace(/^www\./,'');
  const page=publicURL(location.href), site=publicURL(searchURL);
  if (!page || !site) return {error:'public'};
  if (host(page)!==host(site)) return {error:'host'};
  if (document.visibilityState!=='visible' || document.querySelector([
    'input[type="password"]', 'input[autocomplete="one-time-code"]', '[data-sitekey]',
    '[id*="captcha" i]', '[class*="captcha" i]', 'iframe[src*="captcha" i]',
    'iframe[src*="challenge" i]', 'form[action*="challenge" i]', 'form[action*="login" i]',
    '#challenge-form', '#challenge-running', '.cf-turnstile', '[aria-modal="true"]'
  ].join(','))) return {error:'protected'};

  const images=[],seen=new Set();
  let limited=false;
  for (const img of document.images) {
    if (!img.complete || img.naturalWidth<=1 || img.naturalHeight<=1 || !img.currentSrc) continue;
    const url=publicURL(img.currentSrc);
    if (!url || seen.has(url.href) || (!external && host(url)!==host(site))) continue;
    const r=img.getBoundingClientRect();
    const l=Math.max(0,r.left), t=Math.max(0,r.top);
    const w=Math.min(innerWidth,r.right)-l, h=Math.min(innerHeight,r.bottom)-t;
    if (w<2 || h<2 || img.closest('[hidden],[inert],[aria-hidden="true"]')) continue;
    if (img.checkVisibility && !img.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) continue;
    if (document.elementFromPoint(l+w/2,t+h/2)!==img) continue;
    if (images.length>=500) {limited=true;break;}
    seen.add(url.href);
    images.push({url:url.href,width:img.naturalWidth,height:img.naturalHeight});
  }
  return {page:page.href,images,limited};
}
