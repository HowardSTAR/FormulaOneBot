import english from './en.json';

const language = new URLSearchParams(window.location.search).get('lang') === 'en' ? 'en' : 'ru';
const catalog: Readonly<Record<string, string>> = english;

export function gameText(text: string, values?: readonly unknown[]): string {
  const message = language === 'en' && Object.hasOwn(catalog, text) ? catalog[text] : text;
  return values ? message.replace(/\{\{(\d+)\}\}/g, (_, index) => String(values[Number(index)])) : message;
}

export function localizeGameMarkup() {
  if (language !== 'en') return;
  document.documentElement.lang = language;
  document.title = gameText(document.title);
  const description = document.querySelector<HTMLMetaElement>('meta[name="description"]');
  if (description) description.content = gameText(description.content);
  const app = document.getElementById('app');
  if (!app) return;
  const walker = document.createTreeWalker(app, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = node.nodeValue;
    if (text?.trim()) node.nodeValue = text.replace(text.trim(), gameText(text.trim()));
  }
  for (const element of [app, ...app.querySelectorAll('[aria-label], [title]')]) {
    for (const attribute of ['aria-label', 'title']) {
      const current = element.getAttribute(attribute);
      if (current) element.setAttribute(attribute, gameText(current));
    }
  }
}
