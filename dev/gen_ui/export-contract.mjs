import { readFileSync, writeFileSync } from "node:fs";
import { exportAgentContract } from "./dist/generative-ui/catalog.mjs";
import { chatCatalog } from "./local-buttons.mjs";

const names = [
	"Container",
	"Card",
	"Alert",
	"Table",
	"Table.Column",
	"Input",
	"Progress",
	"OverflowTitle",
	"Slider",
	"Switcher",
	"Divider",
	"Tag",
	"Button",
];
const components = Object.fromEntries(
	names.map((name) => {
		const key = "bk." + name;
		return [key, chatCatalog.components[key]];
	}),
);
const contract = exportAgentContract({ ...chatCatalog, components });
const marker = contract.prompt.indexOf("目录：");
if (marker < 0) throw Error("chat-x prompt format changed");
contract.prompt =
	contract.prompt.slice(0, marker) +
	readFileSync(new URL("./prompt.md", import.meta.url), "utf8").trimEnd();
writeFileSync(process.argv[2], JSON.stringify(contract, null, 2) + "\n");
