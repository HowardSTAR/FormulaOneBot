import { useLanguage as usePageLanguage } from '../helpers/language';
import { Link } from "react-router-dom";

export function LegalFooter() {
  const { t: translatePage } = usePageLanguage();
  return (
    <footer className="legal-footer">
      <div className="legal-footer-heading">
        <strong>{translatePage("F1Hub · проект TurboTears")}</strong>
        <span>{translatePage("Независимая гоночная аналитика")}</span>
      </div>
      <p>{translatePage("Независимый некоммерческий информационный проект для поклонников автоспорта. Проект не является официальным продуктом и не связан с Formula One Group, FIA, командами, гонщиками или организаторами этапов.")}</p>
      <p lang="en" className="legal-footer-trademark">
        This website is unofficial and is not associated in any way with the Formula 1
        companies. F1, FORMULA ONE, FORMULA 1, FIA FORMULA ONE WORLD CHAMPIONSHIP,
        GRAND PRIX and related marks are trade marks of Formula One Licensing B.V.
      </p>
      <nav aria-label={translatePage("Правовая информация")}>
        <Link to="/privacy">{translatePage("Конфиденциальность")}</Link>
        <Link to="/terms">{translatePage("Условия использования")}</Link>
        <Link to="/legal/ip">{translatePage("Интеллектуальная собственность")}</Link>
        <Link to="/about/data">{translatePage("Источники данных")}</Link>
        <Link to="/account/delete">{translatePage("Удаление данных")}</Link>
        <Link to="/contact-admin">{translatePage("Связаться")}</Link>
      </nav>
      <small>© {new Date().getFullYear()}{translatePage(" TurboTears. Исходный код и сторонние материалы лицензируются отдельно.")}</small>
    </footer>
  );
}
