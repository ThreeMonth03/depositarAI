import { getLocale, getMessages, subscribeLocale } from "./locale";

import "./main";

const description = document.querySelector<HTMLMetaElement>(
  'meta[name="description"]',
);
function updateDocumentLanguage() {
  document.documentElement.lang = getLocale();
  if (description) description.content = getMessages().siteDescription;
}

updateDocumentLanguage();
subscribeLocale(updateDocumentLanguage);
