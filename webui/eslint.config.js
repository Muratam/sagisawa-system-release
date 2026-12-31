import js from "@eslint/js";
import hooks from "eslint-plugin-react-hooks";
import { defineConfig, globalIgnores } from "eslint/config";
import ts from "typescript-eslint";

/** 会話とツールの記録の文を、HTML として扱わない（文字としてだけ出す） */
const noHtml = {
  rules: {
    "no-restricted-syntax": ["error", { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML'], AssignmentExpression[left.property.name=/^(inner|outer)HTML$/], CallExpression[callee.property.name=/^(insertAdjacentHTML|setHTMLUnsafe|parseHTMLUnsafe)$/]", message: "文を HTML として入れない" }],
  },
};

export default defineConfig([globalIgnores(["dist/"]), js.configs.recommended, ts.configs.recommended, hooks.configs.flat.recommended, noHtml]);
