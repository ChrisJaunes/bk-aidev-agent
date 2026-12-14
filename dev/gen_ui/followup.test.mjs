import assert from "node:assert/strict";
import test from "node:test";
import {
	chatCatalog,
	compatibleCatalog,
	renderMessage,
} from "./local-buttons.mjs";

test("only expose the legacy callback to historical cards", () => {
	assert.ok(compatibleCatalog.actions["monitor.analyzeAlarm"]);
	assert.ok(!chatCatalog.actions["monitor.analyzeAlarm"]);
	assert.ok(chatCatalog.actions.sendMessage);
});

test("send literal and state-bound messages without evaluating substitutions", () => {
	assert.equal(renderMessage({ message: "继续" }), "继续");
	for (const value of [0, false, "ALM-3072", "$&"]) {
		assert.equal(
			renderMessage({ message: "追问 {value}", value }),
			"追问 " + value,
		);
	}
});

test("reject invalid or oversized payloads", () => {
	for (const params of [
		{ message: "   " },
		{ message: "{value}" },
		{ message: "test", value: 1 },
		{ message: "{value}", value: " " },
		{ message: "x".repeat(1001) },
		{ message: "hello", url: "unknown" },
		{ message: "{value}".repeat(5), value: "x".repeat(256) },
	])
		assert.throws(() => renderMessage(params));
});
