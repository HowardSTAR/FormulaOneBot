import { useLanguage as usePageLanguage } from '../helpers/language';
import { useLocation, useNavigate } from "react-router-dom";
import { isSectionRoot } from '../helpers/navigation';

type BackButtonProps = {
  fallback?: string;
  children?: React.ReactNode;
  className?: string;
};

/** Кнопка «Назад» — возвращает на предыдущую страницу в истории. */
export function BackButton({ fallback, className = "btn-back" }: BackButtonProps) {
  const { t: translatePage } = usePageLanguage();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  if (isSectionRoot(pathname)) return null;

  const handleClick = () => {
    if (Number(window.history.state?.idx) > 0) {
      navigate(-1);
    } else {
      navigate(fallback ?? "/");
    }
  };

  return (
    <button type="button" data-analytics-action="back" className={className} onClick={handleClick} aria-label={translatePage("Назад")} title={translatePage("Назад")}>
      <span className="back-button-arrow" aria-hidden="true">←</span>
    </button>
  );
}
