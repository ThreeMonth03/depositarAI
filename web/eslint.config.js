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

const njsModules = ["deploy/**/*.js"];

export default defineConfig(
  globalIgnores(["dist/", "playwright-report/", "test-results/"]),
  { ignores: ["src/generated/**"] },
  {
    files: ["**/*.{js,cjs,mjs,ts,tsx}"],
    plugins: { "simple-import-sort": simpleImportSort },
    rules: {
      "simple-import-sort/imports": [
        "error",
        {
          // Load side-effect imports after their dependencies, in source order.
          groups: [["^node:"], ["^@?\\w"], ["^"], ["^\\."], ["^\\u0000"]],
        },
      ],
      "simple-import-sort/exports": "error",
    },
    extends: [js.configs.recommended],
  },
  {
    files: ["**/*.{js,mjs,ts,tsx}"],
    ignores: njsModules,
    extends: [
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
    ],
  },
  {
    files: [
      ...njsModules,
      "scripts/**/*.{cjs,mjs}",
      "tests/**/*.cjs",
      "src/**/*.{ts,tsx}",
    ],
    plugins: { sonarjs },
    rules: {
      complexity: ["error", 10],
      "sonarjs/cognitive-complexity": ["error", 15],
    },
  },
  {
    files: ["{deploy,scripts,tests}/**/*.{cjs,js,mjs}"],
    rules: {
      "consistent-return": "error",
      "max-lines": ["error", 1000],
      "no-param-reassign": "error",
      "no-shadow": "error",
      "sonarjs/super-linear-regex": "error",
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    extends: [tseslint.configs.strictTypeChecked],
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },
  {
    files: ["src/**/*.tsx"],
    plugins: { "jsx-a11y": jsxA11y },
    rules: {
      "jsx-a11y/click-events-have-key-events": "error",
      "jsx-a11y/mouse-events-have-key-events": "error",
      "jsx-a11y/no-access-key": "error",
    },
  },
  {
    files: ["src/**/*.{js,ts,tsx}"],
    languageOptions: { globals: globals.browser },
  },
  {
    files: ["*.{js,ts}", "{acceptance,scripts,tests}/**/*.{cjs,mjs,ts,tsx}"],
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
      "no-unused-vars": ["error", { caughtErrors: "none" }],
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
          caughtErrors: "none",
          varsIgnorePattern: "^(blocked|publishCounts|record|sampled|subject)$",
        },
      ],
    },
  },
);
