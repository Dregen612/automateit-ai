(expectedHost, pinnedChat) => {
    if (location.protocol !== "https:" || location.hostname !== expectedHost) return [];
    if (document.querySelector("input[type=password], input[autocomplete=one-time-code]")) return [];
    const rules = {
        "claude.ai": "[data-testid=user-message], .font-claude-response",
        "chatgpt.com": "[data-message-author-role]",
        "grok.com": "[data-testid=message-bubble], .message-bubble",
        "web.telegram.org": ".MessageList .message-content .text-content, .bubbles .bubble .message"
    };
    if (!rules[expectedHost]) return [];
    if (expectedHost === "web.telegram.org" &&
        (!location.hash || location.href !== pinnedChat)) return [];
    const nodes = Array.from(document.querySelectorAll(rules[expectedHost]));
    return nodes.slice(-16).filter(node =>
        node.getClientRects().length && !node.closest("form, nav, aside, [contenteditable=true]")
    ).map(node => node.innerText.trim().slice(-1600)).filter(Boolean);
}
