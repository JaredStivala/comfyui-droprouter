import { app } from "../../scripts/app.js";

app.registerExtension({
  name: "DropRouter",
  settings: [
    {
      id: "DropRouter.ApiKey",
      name: "API key",
      category: ["DropRouter", "Account", "API key"],
      type: "text",
      defaultValue: "",
      tooltip: "Create a key at droprouter.com. DROPROUTER_API_KEY in the environment is used first.",
      attrs: { type: "password", autocomplete: "off" },
    },
  ],
});
