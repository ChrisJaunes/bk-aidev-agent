import { z } from "zod";
import { baseCatalog, defineUICatalog } from "./dist/generative-ui/catalog.mjs";
const params = z.strictObject({ alarmId: z.string().regex(/^ALM-[0-9]{4}$/) });
export const catalog = defineUICatalog({
	id: "monitor",
	version: "1",
	extends: [baseCatalog],
	actions: {
		"monitor.openAlarm": { description: "本地查看模拟告警", params },
		"monitor.analyzeAlarm": { description: "在当前会话询问模型", params },
	},
});

const followup = z.strictObject({
	message: z.string().min(1).max(1000),
	value: z
		.union([z.string().min(1).max(256), z.number(), z.boolean()])
		.optional(),
});
export const chatCatalog = defineUICatalog({
	id: "chat",
	version: "2",
	extends: [baseCatalog],
	actions: {
		sendMessage: {
			description:
				"点击后向当前会话发送模型生成的追问，可用 {value} 引用 value 参数",
			params: followup,
		},
		"monitor.openAlarm": catalog.actions["monitor.openAlarm"],
	},
});
export const compatibleCatalog = defineUICatalog({
	id: "chat",
	version: "2",
	extends: [chatCatalog],
	actions: { "monitor.analyzeAlarm": catalog.actions["monitor.analyzeAlarm"] },
});
export function renderMessage(params) {
	const { message, value } = followup.parse(params);
	const text = message.trim();
	const hasValue = value !== undefined;
	if (
		text.includes("{value}") !== hasValue ||
		(hasValue && !String(value).trim())
	)
		throw Error("请检查追问参数");
	const resolved = hasValue
		? text.replaceAll("{value}", () => String(value).trim())
		: text;
	if (
		!resolved ||
		resolved.length > 1000 ||
		/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(resolved)
	)
		throw Error("追问内容无效");
	return resolved;
}
