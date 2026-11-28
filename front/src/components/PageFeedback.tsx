import { useLanguage as usePageLanguage } from '../helpers/language';
import { Link } from "react-router-dom";

export function PageFeedback({ message = "Не удалось получить данные. Проверьте соединение и попробуйте снова.", retry, parent }: { message?: string; retry?: () => void; parent?: { to: string; label: string } }) {
  const { t: translatePage } = usePageLanguage();
  return <section className="ui-feedback" role="alert">
    <h2>{translatePage("Не удалось загрузить")}</h2><p>{translatePage(message)}</p>
    <div className="ui-feedback-actions">
      {retry && <button type="button" className="action-button" onClick={retry}>{translatePage("Повторить")}</button>}
      {parent && <Link className="ui-action-link" to={parent.to}>{translatePage(parent.label)}</Link>}
    </div>
  </section>;
}
