import { Link } from 'react-router-dom';
import { useLanguage } from '../helpers/language';

export function RegistrationLegalNotice() {
  const { t } = useLanguage();
  return <p className="account-hint">{t('Создавая профиль, вы принимаете ')}
    <Link to="/terms" target="_blank" rel="noreferrer">{t('условия использования')}</Link>.
    {' '}<Link to="/privacy" target="_blank" rel="noreferrer">{t('Как обрабатываются ваши данные')}</Link>.
  </p>;
}
