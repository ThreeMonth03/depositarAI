import js from "@eslint/js";
import { defineConfig, globalIgnores } from "eslint/config";
import jsxA11y from "eslint-plugin-jsx-a11y-x";
import reactHooks from "eslint-plugin-react-hooks";
import simpleImportSort from "eslint-plugin-simple-import-sort";
import sonarjs from "eslint-plugin-sonarjs";
import globals from "globals";
import tseslint from "typescript-eslint";

// The root eslint.config.mjs applies this configuration outside web/.
export { includeIgnoreFile } from "eslint/config";

const kinds = "*.{js,jsx,cjs,mjs,ts,tsx,cts,mts}";
const njsModules = ["deploy/**/*.js"];
// Old functions above the limit of 10 may not grow. The number is the highest
// one in the file. Lower it when you split that function.
const complexityCeilings = {
  "src/result-cards.tsx": 24,
  "src/result-conditions.ts": 23,
  "src/result-notices.tsx": 21,
  "src/result-overview.tsx": 14,
  "src/search-results.tsx": 40,
  "src/search/session.ts": 16,
};

export default defineConfig(
  globalIgnores(["dist/", "playwright-report/", "test-results/"]),
  { ignores: ["src/generated/**"] },
  {
    files: ["**/" + kinds],
    plugins: { "simple-import-sort": simpleImportSort, sonarjs },
    rules: {
      "simple-import-sort/imports": [
        "error",
        {
          // Load side-effect imports after their dependencies, in source order.
          groups: [["^node:"], ["^@?\\w"], ["^"], ["^\\."], ["^\\u0000"]],
        },
      ],
      "simple-import-sort/exports": "error",
      complexity: ["error", 10],
      "consistent-return": "error",
      "max-lines": ["error", 1000],
      "no-param-reassign": "error",
      "no-shadow": "error",
      "sonarjs/cognitive-complexity": ["error", 15],
      "sonarjs/super-linear-regex": "error",
    },
    extends: [js.configs.recommended],
  },
  ...Object.entries(complexityCeilings).map(([file, threshold]) => ({
    files: [file],
    rules: { "sonarjs/cyclomatic-complexity": ["error", { threshold }] },
  })),
  {
    files: ["**/*.{js,jsx,mjs,ts,tsx,cts,mts}"],
    ignores: njsModules,
    extends: [
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
    ],
  },
  {
    files: ["src/**/*.{ts,tsx,cts,mts}"],
    extends: [tseslint.configs.strictTypeChecked],
    rules: {
      "sonarjs/deprecation": "error",
      "sonarjs/function-return-type": "error",
      "sonarjs/no-alphabetical-sort": "error",
      "sonarjs/prefer-regexp-exec": "error",
    },
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },
  {
    files: ["src/**/*.{jsx,tsx}"],
    extends: [jsxA11y.configs.recommended],
  },
  {
    files: ["src/**/" + kinds],
    languageOptions: { globals: globals.browser },
  },
  {
    files: [kinds, "{acceptance,scripts,tests}/**/" + kinds],
    languageOptions: { globals: globals.node },
  },
  {
    // nginx runs these modules with njs. Its parser has no optional catch
    // binding and lacks the ES2015 syntax listed below.
    files: njsModules,
    languageOptions: {
      ecmaVersion: 2018,
      globals: {
        Buffer: "readonly",
        crypto: "readonly",
        ngx: "readonly",
      },
    },
    rules: {
      "no-restricted-syntax": [
        "error",
        ...[
          "ArrayPattern",
          "AssignmentPattern",
          "ClassDeclaration",
          "ClassExpression",
          "ForOfStatement",
          "ObjectPattern",
          "SpreadElement",
          ":function[generator=true]",
        ].map((selector) => ({ selector, message: "njs can't parse this." })),
      ],
      "no-unused-vars": ["error", { caughtErrorsIgnorePattern: "^_" }],
    },
  },
  {
    // Rendering appends this file to abuse.js and adds the exports.
    files: ["deploy/config/public-entry/antibot/abuse-control.js"],
    languageOptions: { globals: { hashes: "readonly" } },
    rules: {
      "no-unused-vars": [
        "error",
        {
          caughtErrorsIgnorePattern: "^_",
          varsIgnorePattern: "^(blocked|publishCounts|record|sampled|subject)$",
        },
      ],
    },
  },
);
