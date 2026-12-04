const configuredOperator = import.meta.env.VITE_LEGAL_OPERATOR_NAME?.trim();
const configuredAddress = import.meta.env.VITE_LEGAL_OPERATOR_ADDRESS?.trim();
const configuredEmail = import.meta.env.VITE_LEGAL_CONTACT_EMAIL?.trim();
const configuredStorageLocation = import.meta.env.VITE_DATA_STORAGE_LOCATION?.trim();

export const legalConfig = {
  effectiveDate: "3 декабря 2026 года",
  operatorName: configuredOperator || "Григорьев Всеволод Дмитриевич",
  operatorAddress: configuredAddress || "",
  contactEmail: configuredEmail || "sevagrigoryev@gmail.com",
  dataStorageLocation:
    configuredStorageLocation || "Российская Федерация",
};

