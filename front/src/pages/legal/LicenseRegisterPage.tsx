import { useLanguage as usePageLanguage } from '../../helpers/language';
import { Link, useLocation } from 'react-router-dom';
import thirdParty from '../../../../THIRD_PARTY_NOTICES.md?raw';
import assets from '../../../../ASSET_LICENSES.md?raw';
import './legal.css';
export default function LicenseRegisterPage() {
  const { t: translatePage } = usePageLanguage();
  const isAssets = useLocation().pathname === '/legal/assets';
  const content = isAssets ? assets : thirdParty;
  const sections = content.split(/^## /m).map(part => {
    const [heading,...lines] = part.replace(/^# /,'').split('\n');
    return {heading, paragraphs:lines.join('\n').trim().split(/\n\n+/)};
  });
  return <article className="legal-page"><Link to="/legal/ip">{translatePage("← Интеллектуальная собственность")}</Link>
    <h1>{isAssets ? translatePage("Реестр материалов") : translatePage("Сторонние компоненты")}</h1>
    <p>{translatePage("Источники и лицензии компонентов и материалов. Подробности сохранены на языке оригинала.")}</p>
    <details><summary>{translatePage("Открыть подробный реестр")}</summary><div className="ui-legal-register">{sections.map((section,i)=><section key={i}><h2>{translatePage(section.heading)}</h2>{section.paragraphs.map((text,j)=><p key={j}>{text.replace(/`/g,'').replace(/<(https?:\/\/[^>]+)>/g,'$1')}</p>)}</section>)}</div></details>
  </article>;
}
