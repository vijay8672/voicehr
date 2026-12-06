import base from "./playwright.config";
export default { ...base, testMatch: /audit\.manual\.ts/, timeout: 180_000 };
