
/* ==========================================================
   GASLINK AI ASSISTANT
   Main chat interface and floating assistant widget
   Compatible with:
   - ai_assistant/templates/chat.html
   - ai_assistant/templates/assistant_widget.html
   - Django AI Assistant API
   ========================================================== */

(function () {
    "use strict";

    /* ======================================================
       1. CONFIGURATION
       ====================================================== */

    const body = document.body;

    const mainConfig = {
        agentType: body.dataset.agentType || "",
        sendUrl: body.dataset.sendUrl || "",
        historyUrl: body.dataset.historyUrl || "",
        chatUrl: body.dataset.chatUrl || "",
    };

    const elements = {
        chatForm: document.getElementById("chatForm"),
        chatInput: document.getElementById("chatInput"),
        sendButton: document.getElementById("sendButton"),

        messagesList: document.getElementById("messagesList"),
        messagesContainer: document.getElementById("messagesContainer"),
        welcomeScreen: document.getElementById("welcomeScreen"),

        chatNotification: document.getElementById("chatNotification"),

        conversationInput:
            document.getElementById("conversationId"),

        conversationsList:
            document.getElementById("conversationList"),

        newChatButton:
            document.getElementById("newChatButton"),

        refreshConversations:
            document.getElementById("refreshConversations"),

        openSidebar:
            document.getElementById("openSidebar"),

        closeSidebar:
            document.getElementById("closeSidebar"),

        sidebar:
            document.getElementById("aiSidebar"),

        renameModal:
            document.getElementById("renameModal"),

        renameForm:
            document.getElementById("renameForm"),

        renameInput:
            document.getElementById("conversationTitle"),

        renameConversationInput:
            document.getElementById("renameConversationId"),
    };

    let activeConversationId = "";
    let mainRequestInProgress = false;
    let widgetRequestInProgress = false;
    let conversationBeingRenamed = "";

    /* ======================================================
       2. GENERAL HELPERS
       ====================================================== */

    function getCookie(name) {
        const cookies = document.cookie
            ? document.cookie.split(";")
            : [];

        for (const cookie of cookies) {
            const trimmed = cookie.trim();

            if (trimmed.startsWith(name + "=")) {
                return decodeURIComponent(
                    trimmed.substring(name.length + 1)
                );
            }
        }

        return "";
    }

    function getCsrfToken(form = null) {
        const cookieToken = getCookie("csrftoken");

        if (cookieToken) {
            return cookieToken;
        }

        const input = form?.querySelector(
            'input[name="csrfmiddlewaretoken"]'
        );

        return input?.value || "";
    }

    async function requestJSON(url, options = {}) {
        const headers = new Headers(options.headers || {});

        headers.set("X-Requested-With", "XMLHttpRequest");

        headers.set("Accept", "application/json");

        const response = await fetch(url, {
            ...options,
            headers,
            credentials: "same-origin",
        });

        const contentType =
            response.headers.get("content-type") || "";

        let data = {};

        if (contentType.includes("application/json")) {
            data = await response.json();
        } else {
            const text = await response.text();

            if (!response.ok) {
                throw new Error(
                    "The server returned an unexpected response. " +
                    "Please refresh the page and try again."
                );
            }

            throw new Error(
                "The server did not return a valid JSON response."
            );
        }

        if (!response.ok || data.success === false) {
            let message =
                data.error ||
                data.message ||
                "Something went wrong. Please try again.";

            if (typeof message !== "string") {
                message = "Please check your request and try again.";
            }

            throw new Error(message);
        }

        return data;
    }

    function createElement(tag, className = "", text = "") {
        const element = document.createElement(tag);

        if (className) {
            element.className = className;
        }

        if (text) {
            element.textContent = text;
        }

        return element;
    }

    function formatTime(value) {
        if (!value) {
            return new Date().toLocaleTimeString([], {
                hour: "2-digit",
                minute: "2-digit",
            });
        }

        const date = new Date(value);

        if (Number.isNaN(date.getTime())) {
            return "";
        }

        return date.toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
        });
    }

    function getConversationId(data) {
        return (
            data?.conversation?.id ||
            data?.conversation_id ||
            data?.conversation?.conversation_id ||
            ""
        );
    }

    function getResponseText(data) {
        return (
            data?.response ||
            data?.assistant_message?.content ||
            data?.message?.content ||
            ""
        );
    }

    function scrollToBottom(container) {
        if (!container) return;

        container.scrollTop = container.scrollHeight;
    }

    function showNotification(
        element,
        message,
        type = "error"
    ) {
        if (!element) return;

        element.textContent = message;
        element.className = "chat-notification";
        element.classList.add(type);
        element.hidden = false;

        window.clearTimeout(element._notificationTimer);

        element._notificationTimer = window.setTimeout(() => {
            element.hidden = true;
        }, 6000);
    }

    function hideNotification(element) {
        if (!element) return;

        element.hidden = true;
        element.textContent = "";
    }

    function setButtonLoading(button, loading) {
        if (!button) return;

        button.disabled = loading;

        button.classList.toggle("loading", loading);

        if (loading) {
            button.dataset.originalHtml = button.innerHTML;
            button.innerHTML =
                '<i class="fa-solid fa-spinner fa-spin"></i>';
        } else if (button.dataset.originalHtml) {
            button.innerHTML = button.dataset.originalHtml;
            delete button.dataset.originalHtml;
        }
    }

    function getConversationUrl(id, action = "") {
        const base = mainConfig.chatUrl.replace(/\/?$/, "/");

        return (
            base +
            "conversation/" +
            encodeURIComponent(id) +
            "/" +
            action
        );
    }

    function setConversationId(id) {
        activeConversationId = id || "";

        if (elements.conversationInput) {
            elements.conversationInput.value =
                activeConversationId;
        }
    }

    /* ======================================================
       3. MESSAGE RENDERING
       ====================================================== */

    function appendMainMessage(
        content,
        sender = "assistant",
        createdAt = null
    ) {
        if (!elements.messagesList) return null;

        const isUser = sender === "user" ||
            sender === "USER";

        const message = createElement(
            "div",
            "ai-message" + (isUser ? " user" : "")
        );

        const avatar = createElement(
            "div",
            "ai-message-avatar"
        );

        const avatarIcon = document.createElement("i");

        avatarIcon.className = isUser
            ? "fa-solid fa-user"
            : "fa-solid fa-fire-flame-curved";

        avatar.appendChild(avatarIcon);

        const messageBody = createElement(
            "div",
            "ai-message-body"
        );

        const senderLabel = createElement(
            "div",
            "ai-message-sender",
            isUser ? "You" : "GASLINK AI"
        );

        const bubble = createElement(
            "div",
            "ai-message-bubble"
        );

        // textContent prevents HTML/script injection.
        bubble.textContent = content || "";

        const time = createElement(
            "div",
            "ai-message-time",
            formatTime(createdAt)
        );

        messageBody.append(
            senderLabel,
            bubble,
            time
        );

        message.append(avatar, messageBody);

        elements.messagesList.appendChild(message);

        scrollToBottom(elements.messagesContainer);

        return message;
    }

    function createTypingIndicator(container, widget = false) {
        if (!container) return null;

        if (widget) {
            const indicator = createElement(
                "div",
                "ai-widget-message assistant"
            );

            indicator.classList.add("typing");

            const bubble = createElement(
                "div",
                "ai-widget-message-bubble"
            );

            bubble.textContent = "GASLINK AI is typing...";

            indicator.appendChild(bubble);

            container.appendChild(indicator);

            scrollToBottom(container);

            return indicator;
        }

        const indicator = createElement(
            "div",
            "ai-message"
        );

        const avatar = createElement(
            "div",
            "ai-message-avatar"
        );

        const icon = document.createElement("i");
        icon.className = "fa-solid fa-fire-flame-curved";

        avatar.appendChild(icon);

        const messageBody = createElement(
            "div",
            "ai-message-body"
        );

        const sender = createElement(
            "div",
            "ai-message-sender",
            "GASLINK AI"
        );

        const dots = createElement(
            "div",
            "ai-typing-indicator"
        );

        for (let index = 0; index < 3; index++) {
            dots.appendChild(
                document.createElement("span")
            );
        }

        messageBody.append(sender, dots);
        indicator.append(avatar, messageBody);

        container.appendChild(indicator);

        scrollToBottom(container);

        return indicator;
    }

    function appendWidgetMessage(
        container,
        content,
        sender = "assistant"
    ) {
        if (!container) return;

        const message = createElement(
            "div",
            "ai-widget-message " + sender
        );

        const bubble = createElement(
            "div",
            "ai-widget-message-bubble"
        );

        bubble.textContent = content || "";

        message.appendChild(bubble);

        container.appendChild(message);

        scrollToBottom(container);
    }

    /* ======================================================
       4. MAIN CHAT DISPLAY
       ====================================================== */

    function showWelcomeScreen() {
        if (elements.welcomeScreen) {
            elements.welcomeScreen.hidden = false;
        }

        if (elements.messagesContainer) {
            elements.messagesContainer.hidden = true;
        }
    }

    function hideWelcomeScreen() {
        if (elements.welcomeScreen) {
            elements.welcomeScreen.hidden = true;
        }

        if (elements.messagesContainer) {
            elements.messagesContainer.hidden = false;
        }
    }

    function clearMainMessages() {
        if (elements.messagesList) {
            elements.messagesList.innerHTML = "";
        }
    }

    function startNewConversation() {
        if (mainRequestInProgress) return;

        setConversationId("");

        clearMainMessages();

        hideNotification(elements.chatNotification);

        showWelcomeScreen();

        document.querySelectorAll(
            ".conversation-item"
        ).forEach(item => {
            item.classList.remove("active");
        });

        closeAllConversationMenus();

        if (elements.chatInput) {
            elements.chatInput.value = "";
            elements.chatInput.style.height = "auto";
            elements.chatInput.focus();
        }
    }

    /* ======================================================
       5. MAIN CHAT MESSAGE SENDING
       ====================================================== */

    async function sendMainMessage(event) {
        event.preventDefault();

        if (
            mainRequestInProgress ||
            !elements.chatForm ||
            !elements.chatInput
        ) {
            return;
        }

        const message = elements.chatInput.value.trim();

        if (!message) return;

        hideNotification(elements.chatNotification);

        const formData = new FormData(elements.chatForm);

        formData.set("message", message);

        if (activeConversationId) {
            formData.set(
                "conversation_id",
                activeConversationId
            );
        }

        mainRequestInProgress = true;

        hideWelcomeScreen();

        appendMainMessage(message, "user");

        elements.chatInput.value = "";
        elements.chatInput.style.height = "auto";

        const typing = createTypingIndicator(
            elements.messagesList
        );

        setButtonLoading(elements.sendButton, true);

        try {
            const data = await requestJSON(
                elements.chatForm.action || mainConfig.sendUrl,
                {
                    method: "POST",
                    body: formData,
                    headers: {
                        "X-CSRFToken": getCsrfToken(
                            elements.chatForm
                        ),
                    },
                }
            );

            if (typing) typing.remove();

            const returnedId = getConversationId(data);

            if (returnedId) {
                setConversationId(returnedId);
            }

            const responseText = getResponseText(data);

            if (!responseText) {
                throw new Error(
                    "The assistant returned an empty response."
                );
            }

            appendMainMessage(
                responseText,
                "assistant",
                data.assistant_message?.created_at
            );

            await loadConversationHistory();

            markActiveConversation(activeConversationId);

        } catch (error) {
            if (typing) typing.remove();

            showNotification(
                elements.chatNotification,
                error.message ||
                "Unable to send your message."
            );

        } finally {
            mainRequestInProgress = false;

            setButtonLoading(elements.sendButton, false);

            elements.chatInput.focus();

            scrollToBottom(elements.messagesContainer);
        }
    }

    if (elements.chatForm) {
        elements.chatForm.addEventListener(
            "submit",
            sendMainMessage
        );
    }

    /* ======================================================
       6. TEXTAREA BEHAVIOUR
       ====================================================== */

    function configureTextarea(textarea, form = null) {
        if (!textarea) return;

        textarea.addEventListener("input", function () {
            this.style.height = "auto";

            this.style.height = Math.min(
                this.scrollHeight,
                140
            ) + "px";
        });

        textarea.addEventListener("keydown", function (event) {
            if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.isComposing
            ) {
                event.preventDefault();

                if (form) {
                    form.requestSubmit();
                }
            }
        });
    }

    configureTextarea(
        elements.chatInput,
        elements.chatForm
    );

    /* ======================================================
       7. CONVERSATION LIST
       ====================================================== */

    function closeAllConversationMenus() {
        document.querySelectorAll(
            ".conversation-dropdown"
        ).forEach(menu => {
            menu.hidden = true;
            menu.classList.remove("open");
        });

        document.querySelectorAll(
            ".conversation-menu-button"
        ).forEach(button => {
            button.setAttribute("aria-expanded", "false");
        });
    }

    function markActiveConversation(id) {
        document.querySelectorAll(
            ".conversation-item"
        ).forEach(item => {
            item.classList.toggle(
                "active",
                String(item.dataset.conversationId) ===
                String(id)
            );
        });
    }

    function createConversationItem(conversation) {
        const id = String(conversation.id || "");

        if (!id) return null;

        const item = createElement(
            "div",
            "conversation-item"
        );

        item.dataset.conversationId = id;

        if (id === String(activeConversationId)) {
            item.classList.add("active");
        }

        const openButton = createElement(
            "button",
            "conversation-open"
        );

        openButton.type = "button";
        openButton.dataset.conversationId = id;

        const messageIcon = document.createElement("i");
        messageIcon.className = "fa-regular fa-message";

        const title = createElement(
            "span",
            "conversation-title",
            conversation.title || "New conversation"
        );

        openButton.append(messageIcon, title);

        const menu = createElement(
            "div",
            "conversation-menu"
        );

        const menuButton = createElement(
            "button",
            "conversation-menu-button"
        );

        menuButton.type = "button";
        menuButton.setAttribute(
            "aria-label",
            "Conversation options"
        );

        const menuIcon = document.createElement("i");
        menuIcon.className = "fa-solid fa-ellipsis";

        menuButton.appendChild(menuIcon);

        const dropdown = createElement(
            "div",
            "conversation-dropdown"
        );

        dropdown.hidden = true;

        const renameButton = createElement(
            "button",
            "rename-conversation"
        );

        renameButton.type = "button";
        renameButton.dataset.conversationId = id;

        const renameIcon = document.createElement("i");
        renameIcon.className = "fa-solid fa-pen";

        renameButton.append(
            renameIcon,
            document.createTextNode(" Rename")
        );

        const archiveButton = createElement(
            "button",
            "archive-conversation"
        );

        archiveButton.type = "button";
        archiveButton.dataset.conversationId = id;

        const archiveIcon = document.createElement("i");
        archiveIcon.className = "fa-solid fa-box-archive";

        archiveButton.append(
            archiveIcon,
            document.createTextNode(" Archive")
        );

        dropdown.append(renameButton, archiveButton);

        menu.append(menuButton, dropdown);

        item.append(openButton, menu);

        return item;
    }

    function renderConversationList(conversations) {
        if (!elements.conversationsList) return;

        elements.conversationsList.innerHTML = "";

        if (!Array.isArray(conversations) ||
            conversations.length === 0) {

            const empty = createElement(
                "div",
                "empty-conversations"
            );

            empty.id = "emptyConversations";

            const icon = document.createElement("i");
            icon.className = "fa-regular fa-comments";

            const heading = createElement(
                "p",
                "",
                "No conversations yet."
            );

            const description = createElement(
                "span",
                "",
                "Start a new conversation to get going."
            );

            empty.append(icon, heading, description);

            elements.conversationsList.appendChild(empty);

            return;
        }

        conversations.forEach(conversation => {
            const item = createConversationItem(conversation);

            if (item) {
                elements.conversationsList.appendChild(item);
            }
        });
    }

    async function loadConversationHistory() {
        if (!elements.conversationsList ||
            !mainConfig.historyUrl) {
            return;
        }

        try {
            const data = await requestJSON(
                mainConfig.historyUrl,
                {
                    method: "GET",
                }
            );

            renderConversationList(
                data.conversations || []
            );

        } catch (error) {
            console.error(
                "Unable to load conversation history:",
                error
            );
        }
    }

    /* ======================================================
       8. OPEN EXISTING CONVERSATION
       ====================================================== */

    function renderStoredMessages(messages) {
        clearMainMessages();

        if (!Array.isArray(messages) ||
            messages.length === 0) {
            showWelcomeScreen();
            return;
        }

        hideWelcomeScreen();

        messages.forEach(message => {
            const sender =
                message.sender_type === "USER" ||
                message.sender_type === "user"
                    ? "user"
                    : "assistant";

            appendMainMessage(
                message.content || "",
                sender,
                message.created_at
            );
        });

        scrollToBottom(elements.messagesContainer);
    }

    async function loadConversation(id) {
        if (!id || mainRequestInProgress) return;

        mainRequestInProgress = true;

        hideNotification(elements.chatNotification);

        closeAllConversationMenus();

        const typing = createTypingIndicator(
            elements.messagesList
        );

        try {
            const data = await requestJSON(
                getConversationUrl(id),
                {
                    method: "GET",
                }
            );

            if (typing) typing.remove();

            const conversation = data.conversation || {};

            const messages =
                data.messages ||
                conversation.messages ||
                [];

            setConversationId(id);

            renderStoredMessages(messages);

            markActiveConversation(id);

            if (messages.length === 0) {
                showNotification(
                    elements.chatNotification,
                    "This conversation has no messages yet.",
                    "warning"
                );
            }

        } catch (error) {
            if (typing) typing.remove();

            showNotification(
                elements.chatNotification,
                error.message ||
                "Unable to load this conversation."
            );

        } finally {
            mainRequestInProgress = false;
        }
    }

    /* ======================================================
       9. CONVERSATION CLICK EVENTS
       ====================================================== */

    if (elements.conversationsList) {
        elements.conversationsList.addEventListener(
            "click",
            function (event) {

                const openButton = event.target.closest(
                    ".conversation-open"
                );

                const menuButton = event.target.closest(
                    ".conversation-menu-button"
                );

                const renameButton = event.target.closest(
                    ".rename-conversation"
                );

                const archiveButton = event.target.closest(
                    ".archive-conversation"
                );

                if (openButton) {
                    event.preventDefault();

                    loadConversation(
                        openButton.dataset.conversationId
                    );

                    return;
                }

                if (menuButton) {
                    event.preventDefault();
                    event.stopPropagation();

                    const menu = menuButton
                        .closest(".conversation-menu");

                    const dropdown = menu?.querySelector(
                        ".conversation-dropdown"
                    );

                    const shouldOpen =
                        dropdown?.hidden !== false;

                    closeAllConversationMenus();

                    if (dropdown && shouldOpen) {
                        dropdown.hidden = false;
                        dropdown.classList.add("open");

                        menuButton.setAttribute(
                            "aria-expanded",
                            "true"
                        );
                    }

                    return;
                }

                if (renameButton) {
                    event.preventDefault();
                    event.stopPropagation();

                    const item = renameButton.closest(
                        ".conversation-item"
                    );

                    const title = item?.querySelector(
                        ".conversation-title"
                    )?.textContent.trim() || "";

                    openRenameModal(
                        renameButton.dataset.conversationId,
                        title
                    );

                    closeAllConversationMenus();

                    return;
                }

                if (archiveButton) {
                    event.preventDefault();
                    event.stopPropagation();

                    archiveConversation(
                        archiveButton.dataset.conversationId
                    );
                }
            }
        );
    }

    document.addEventListener("click", function (event) {
        if (!event.target.closest(".conversation-menu")) {
            closeAllConversationMenus();
        }
    });

    /* ======================================================
       10. NEW CONVERSATION
       ====================================================== */

    if (elements.newChatButton) {
        elements.newChatButton.addEventListener(
            "click",
            startNewConversation
        );
    }

    /* ======================================================
       11. REFRESH CONVERSATIONS
       ====================================================== */

    if (elements.refreshConversations) {
        elements.refreshConversations.addEventListener(
            "click",
            async function () {
                const button = this;

                button.classList.add("loading");

                await loadConversationHistory();

                button.classList.remove("loading");
            }
        );
    }

    /* ======================================================
       12. RENAME CONVERSATION
       ====================================================== */

    function openRenameModal(id, currentTitle = "") {
        conversationBeingRenamed = id;

        if (!elements.renameModal ||
            !elements.renameInput) {

            const title = window.prompt(
                "Enter the new conversation title:",
                currentTitle
            );

            if (title && title.trim()) {
                renameConversation(id, title.trim());
            }

            return;
        }

        elements.renameInput.value = currentTitle;

        if (elements.renameConversationInput) {
            elements.renameConversationInput.value = id;
        }

        elements.renameModal.hidden = false;

        elements.renameInput.focus();
        elements.renameInput.select();
    }

    function closeRenameModal() {
        if (elements.renameModal) {
            elements.renameModal.hidden = true;
        }

        conversationBeingRenamed = "";

        if (elements.renameConversationInput) {
            elements.renameConversationInput.value = "";
        }
    }

    async function renameConversation(id, title) {
        if (!id || !title) return;

        const formData = new FormData();

        formData.set("title", title);

        try {
            await requestJSON(
                getConversationUrl(id, "rename/"),
                {
                    method: "POST",
                    body: formData,
                    headers: {
                        "X-CSRFToken": getCsrfToken(
                            elements.renameForm
                        ) || getCsrfToken(elements.chatForm),
                    },
                }
            );

            await loadConversationHistory();

            closeRenameModal();

            showNotification(
                elements.chatNotification,
                "Conversation renamed successfully.",
                "success"
            );

        } catch (error) {
            showNotification(
                elements.chatNotification,
                error.message ||
                "Unable to rename conversation."
            );
        }
    }

    if (elements.renameForm) {
        elements.renameForm.addEventListener(
            "submit",
            function (event) {
                event.preventDefault();

                const title =
                    elements.renameInput?.value.trim() || "";

                const id =
                    elements.renameConversationInput?.value ||
                    conversationBeingRenamed;

                if (!title) {
                    showNotification(
                        elements.chatNotification,
                        "Please enter a conversation title."
                    );

                    return;
                }

                renameConversation(id, title);
            }
        );
    }

    document.querySelectorAll(
        "#closeRenameModal, #cancelRename, [data-close-rename]"
    ).forEach(button => {
        button.addEventListener(
            "click",
            closeRenameModal
        );
    });

    if (elements.renameModal) {
        elements.renameModal.addEventListener(
            "click",
            function (event) {
                if (event.target === elements.renameModal) {
                    closeRenameModal();
                }
            }
        );
    }

    /* ======================================================
       13. ARCHIVE CONVERSATION
       ====================================================== */

    async function archiveConversation(id) {
        if (!id) return;

        const confirmed = window.confirm(
            "Are you sure you want to archive this conversation?"
        );

        if (!confirmed) return;

        try {
            await requestJSON(
                getConversationUrl(id, "archive/"),
                {
                    method: "POST",
                    headers: {
                        "X-CSRFToken": getCsrfToken(
                            elements.chatForm
                        ),
                    },
                }
            );

            if (String(id) === String(activeConversationId)) {
                startNewConversation();
            }

            await loadConversationHistory();

            showNotification(
                elements.chatNotification,
                "Conversation archived successfully.",
                "success"
            );

        } catch (error) {
            showNotification(
                elements.chatNotification,
                error.message ||
                "Unable to archive conversation."
            );
        }
    }

    /* ======================================================
       14. MAIN CHAT SUGGESTIONS
       ====================================================== */

    document.addEventListener("click", function (event) {
        const suggestion = event.target.closest(
            ".suggestion-card, " +
            ".ai-suggestion-card, " +
            "[data-chat-prompt]"
        );

        if (!suggestion || !elements.chatInput) return;

        const prompt =
            suggestion.dataset.chatPrompt ||
            suggestion.dataset.prompt ||
            suggestion.querySelector("strong")?.textContent ||
            suggestion.textContent.trim();

        if (!prompt) return;

        elements.chatInput.value = prompt;

        elements.chatInput.focus();

        elements.chatInput.style.height = "auto";

        elements.chatInput.style.height =
            Math.min(
                elements.chatInput.scrollHeight,
                140
            ) + "px";
    });

    /* ======================================================
       15. MOBILE SIDEBAR
       ====================================================== */

    function setSidebarOpen(open) {
        if (!elements.sidebar) return;

        elements.sidebar.classList.toggle("open", open);
        elements.sidebar.classList.toggle("active", open);

        body.classList.toggle("sidebar-open", open);

        if (elements.openSidebar) {
            elements.openSidebar.setAttribute(
                "aria-expanded",
                String(open)
            );
        }
    }

    if (elements.openSidebar) {
        elements.openSidebar.addEventListener(
            "click",
            function () {
                setSidebarOpen(true);
            }
        );
    }

    if (elements.closeSidebar) {
        elements.closeSidebar.addEventListener(
            "click",
            function () {
                setSidebarOpen(false);
            }
        );
    }

    /* ======================================================
       16. FLOATING ASSISTANT WIDGET
       ====================================================== */

    const widget = {
        toggle: document.getElementById("aiWidgetToggle"),
        panel: document.getElementById("aiWidgetPanel"),
        close: document.getElementById("aiWidgetClose"),

        form: document.getElementById("aiWidgetForm"),
        input: document.getElementById("aiWidgetInput"),
        send: document.getElementById("aiWidgetSend"),

        conversationInput:
            document.getElementById("aiWidgetConversationId"),

        messages:
            document.getElementById("aiWidgetMessages") ||
            document.querySelector(".ai-widget-messages"),
    };

    let widgetConversationId =
        widget.conversationInput?.value || "";

    function setWidgetOpen(open) {
        if (!widget.panel) return;

        widget.panel.hidden = !open;

        if (widget.toggle) {
            widget.toggle.setAttribute(
                "aria-expanded",
                String(open)
            );
        }

        if (open && widget.input) {
            widget.input.focus();
        }
    }

    if (widget.toggle) {
        widget.toggle.addEventListener(
            "click",
            function () {
                const currentlyOpen =
                    widget.panel && !widget.panel.hidden;

                setWidgetOpen(!currentlyOpen);
            }
        );
    }

    if (widget.close) {
        widget.close.addEventListener(
            "click",
            function () {
                setWidgetOpen(false);
            }
        );
    }

    document.querySelectorAll(
        "[data-widget-close]"
    ).forEach(button => {
        button.addEventListener(
            "click",
            function () {
                setWidgetOpen(false);
            }
        );
    });

    /* ======================================================
       17. WIDGET MESSAGE SENDING
       ====================================================== */

    async function sendWidgetMessage(event) {
        event.preventDefault();

        if (
            widgetRequestInProgress ||
            !widget.form ||
            !widget.input
        ) {
            return;
        }

        const message = widget.input.value.trim();

        if (!message) return;

        const formData = new FormData(widget.form);

        formData.set("message", message);

        if (widgetConversationId) {
            formData.set(
                "conversation_id",
                widgetConversationId
            );
        }

        widgetRequestInProgress = true;

        appendWidgetMessage(
            widget.messages,
            message,
            "user"
        );

        widget.input.value = "";
        widget.input.style.height = "auto";

        const typing = createTypingIndicator(
            widget.messages,
            true
        );

        setButtonLoading(widget.send, true);

        try {
            const data = await requestJSON(
                widget.form.action || mainConfig.sendUrl,
                {
                    method: "POST",
                    body: formData,
                    headers: {
                        "X-CSRFToken": getCsrfToken(
                            widget.form
                        ),
                    },
                }
            );

            if (typing) typing.remove();

            const returnedId = getConversationId(data);

            if (returnedId) {
                widgetConversationId = returnedId;

                if (widget.conversationInput) {
                    widget.conversationInput.value =
                        returnedId;
                }
            }

            const responseText = getResponseText(data);

            if (!responseText) {
                throw new Error(
                    "The assistant returned an empty response."
                );
            }

            appendWidgetMessage(
                widget.messages,
                responseText,
                "assistant"
            );

        } catch (error) {
            if (typing) typing.remove();

            appendWidgetMessage(
                widget.messages,
                error.message ||
                "Sorry, I could not process your message.",
                "assistant"
            );

        } finally {
            widgetRequestInProgress = false;

            setButtonLoading(widget.send, false);

            scrollToBottom(widget.messages);

            widget.input.focus();
        }
    }

    if (widget.form) {
        widget.form.addEventListener(
            "submit",
            sendWidgetMessage
        );
    }

    configureTextarea(widget.input, widget.form);

    /* ======================================================
       18. WIDGET QUICK SUGGESTIONS
       ====================================================== */

    document.addEventListener("click", function (event) {
        const suggestion = event.target.closest(
            ".ai-widget-suggestion, " +
            "[data-widget-prompt]"
        );

        if (!suggestion || !widget.input) return;

        const prompt =
            suggestion.dataset.widgetPrompt ||
            suggestion.dataset.prompt ||
            suggestion.textContent.trim();

        if (!prompt) return;

        widget.input.value = prompt;

        widget.input.focus();

        if (widget.form) {
            widget.form.requestSubmit();
        }
    });

    /* ======================================================
       19. KEYBOARD CONTROLS
       ====================================================== */

    document.addEventListener("keydown", function (event) {
        if (event.key !== "Escape") return;

        if (
            elements.renameModal &&
            !elements.renameModal.hidden
        ) {
            closeRenameModal();
        }

        if (widget.panel && !widget.panel.hidden) {
            setWidgetOpen(false);
        }

        setSidebarOpen(false);

        closeAllConversationMenus();
    });

    /* ======================================================
       20. INITIAL PAGE SETUP
       ====================================================== */

    if (widget.panel?.dataset.open === "true") {
        setWidgetOpen(true);
    }

    if (
        elements.conversationsList &&
        mainConfig.historyUrl
    ) {
        loadConversationHistory();
    }

    if (elements.conversationInput?.value) {
        activeConversationId =
            elements.conversationInput.value;
    }

    if (!activeConversationId) {
        showWelcomeScreen();
    }

})();
