document.addEventListener('DOMContentLoaded', () => {
    const trigger = document.getElementById('floatingBuddyTrigger');
    const panel = document.getElementById('floatingBuddyPanel');
    const closeBtn = document.getElementById('floatingBuddyClose');
    const endConvBtn = document.getElementById('floatingBuddyEndConvBtn');
    if (!trigger || !panel) return;

    const form = document.getElementById('floatingBuddyForm');
    const input = document.getElementById('floatingBuddyInput');
    const messages = document.getElementById('floatingBuddyMessages');
    const typing = document.getElementById('floatingBuddyTyping');
    const statusBanner = document.getElementById('floatingBuddyStatusBanner');
    const approvalCard = document.getElementById('floatingBuddyApprovalCard');
    const approvalTitle = document.getElementById('floatingBuddyApprovalTitle');
    const approvalDesc = document.getElementById('floatingBuddyApprovalDesc');
    const confirmBtn = document.getElementById('floatingBuddyConfirmBtn');
    const cancelBtn = document.getElementById('floatingBuddyCancelBtn');

    const chatModeBtn = document.getElementById('floatingModeChatBtn');
    const voiceModeBtn = document.getElementById('floatingModeVoiceBtn');
    const chatView = document.getElementById('floatingBuddyChatView');
    const voiceView = document.getElementById('floatingBuddyVoiceView');

    const voiceStartBtn = document.getElementById('floatingVoiceStartBtn');
    const voiceMuteBtn = document.getElementById('floatingVoiceMuteBtn');
    const voiceEndBtn = document.getElementById('floatingVoiceEndBtn');
    const voiceLangSelect = document.getElementById('floatingVoiceLangSelect');
    const voiceStateBadge = document.getElementById('floatingVoiceStateBadge');
    const voiceStateText = document.getElementById('floatingVoiceStateText');
    const voiceError = document.getElementById('floatingVoiceError');
    const voiceTranscript = document.getElementById('floatingVoiceTranscript');
    const voiceAudioHost = document.getElementById('floatingVoiceAudioHost');

    const conversationsEndpoint = panel.dataset.conversationsEndpoint || '/api/chat/conversations';
    const historyEndpoint = panel.dataset.historyEndpoint || '/api/chat/history';
    const idKey = panel.dataset.storageKey || 'mindcare-buddy-conversation-id';
    const modeKey = panel.dataset.modeStorageKey || 'mindcare-buddy-mode';
    const userSenderKey = panel.dataset.userSender || 'child';
    const userRole = panel.dataset.userRole || (userSenderKey === 'parent' ? 'Parent' : 'Child');
    const convPrefix = panel.dataset.convPrefix || 'conv';
    const voiceMode = panel.dataset.voiceMode || 'ChildBuddy';
    const pendingNavKey = 'mindcare-pending-nav-confirm';

    const CHILD_APPROVED_ROUTES = new Set([
        '/Child/Index', '/Child/Journal', '/Child/Mood', '/Child/MoodCheckIn',
        '/Child/Insights', '/Child/DailyInsights', '/Child/Relaxation',
        '/Assessment/Index', '/Child/Buddy', '/Child/VoiceBuddy'
    ]);
    const PARENT_APPROVED_ROUTES = new Set([
        '/Parent/Index', '/Parent/WeeklyInsights', '/Parent/DailyWellbeingSummary',
        '/Parent/Report', '/Parent/History', '/Parent/Buddy', '/Parent/VoiceBuddy',
        '/Parent/ChildDetails', '/Parent/DailyActivity', '/Home/Demo'
    ]);

    const isApprovedNavRoute = (route) => {
        if (!route || typeof route !== 'string') return false;
        const trimmed = route.trim();
        if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.includes('\\') || trimmed.includes(':')) {
            return false;
        }
        const path = trimmed.split('?')[0];
        const allowed = userRole === 'Parent' ? PARENT_APPROVED_ROUTES : CHILD_APPROVED_ROUTES;
        for (const candidate of allowed) {
            if (candidate.toLowerCase() === path.toLowerCase()) return true;
        }
        return false;
    };

    let historyLoaded = false;
    let activeMode = sessionStorage.getItem(modeKey) === 'voice' ? 'voice' : 'chat';

    const STATES = {
        Idle: 'Idle',
        RequestingPermission: 'RequestingPermission',
        Connecting: 'Connecting',
        Listening: 'Listening',
        Processing: 'Processing',
        Speaking: 'Speaking',
        Reconnecting: 'Reconnecting',
        Disconnected: 'Disconnected',
        Error: 'Error'
    };

    const STATE_LABELS = {
        Idle: 'Idle — Ready to start',
        RequestingPermission: 'Requesting microphone permission...',
        Connecting: 'Connecting...',
        Listening: 'Listening (mic active)',
        Processing: 'Thinking...',
        Speaking: 'Speaking...',
        Reconnecting: 'Reconnecting...',
        Disconnected: 'Disconnected',
        Error: 'Voice unavailable'
    };

    let voiceState = STATES.Idle;
    let activeVoiceSession = null;
    let room = null;
    let micStream = null;
    let isMuted = false;
    let sessionEndedNotified = false;
    let isIntentionalNavigation = false;
    const seenSegments = new Set();

    const getCsrfToken = () => document.querySelector('input[name="__RequestVerificationToken"]')?.value || '';

    const confirmPendingNavigation = async () => {
        const raw = sessionStorage.getItem(pendingNavKey);
        if (!raw) return;
        try {
            const pendingNav = JSON.parse(raw);
            if (!pendingNav?.route || !isApprovedNavRoute(pendingNav.route)) {
                sessionStorage.removeItem(pendingNavKey);
                return;
            }
            const targetPath = pendingNav.route.split('?')[0].toLowerCase();
            if (window.location.pathname.toLowerCase() !== targetPath) return;

            const token = getCsrfToken();
            const res = await fetch('/api/worker/buddy/confirm-navigation', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'RequestVerificationToken': token,
                    'X-CSRF-TOKEN': token
                },
                body: JSON.stringify({
                    conversationId: pendingNav.conversationId || sessionStorage.getItem(idKey),
                    route: pendingNav.route,
                    routeKey: pendingNav.routeKey || null,
                    taskId: pendingNav.taskId || null,
                    correlationId: pendingNav.correlationId || null,
                    inputSource: pendingNav.inputSource || 'text'
                })
            });
            sessionStorage.removeItem(pendingNavKey);
            if (res.ok) {
                const confirmedData = await res.json().catch(() => null);
                if (confirmedData?.confirmationMessage && statusBanner) {
                    statusBanner.textContent = confirmedData.confirmationMessage;
                    statusBanner.classList.remove('d-none');
                }
            }
        } catch {
            sessionStorage.removeItem(pendingNavKey);
        }
    };

    const getConversationId = async () => {
        let id = sessionStorage.getItem(idKey);
        if (id && id.toLowerCase() === 'default') id = null;
        if (!id) {
            try {
                const activeRes = await fetch('/api/worker/buddy/active-conversation');
                if (activeRes.ok) {
                    const activeData = await activeRes.json();
                    if (activeData.hasActive && activeData.conversationId) {
                        id = activeData.conversationId;
                    }
                } else {
                    const res = await fetch(conversationsEndpoint);
                    if (res.ok) {
                        const list = await res.json();
                        if (Array.isArray(list) && list.length > 0) {
                            id = list[0].conversationId;
                        }
                    }
                }
            } catch {
                // fallback below
            }
        }
        if (!id || id.toLowerCase() === 'default') {
            id = crypto.randomUUID ? `${convPrefix}-${crypto.randomUUID()}` : `${convPrefix}-${Date.now()}`;
        }
        sessionStorage.setItem(idKey, id);
        return id;
    };

    const appendMessage = (text, sender) => {
        if (!messages) return;
        const div = document.createElement('div');
        div.className = `floating-msg floating-msg-${sender}`;
        div.textContent = text;
        messages.appendChild(div);
        messages.scrollTop = messages.scrollHeight;
    };

    const loadHistoryOnce = async () => {
        if (historyLoaded || !messages) return;
        historyLoaded = true;
        try {
            const convId = await getConversationId();
            const res = await fetch(`${historyEndpoint}/${encodeURIComponent(convId)}`);
            if (res.ok) {
                const data = await res.json();
                if (data.messages && data.messages.length > 0) {
                    messages.innerHTML = '';
                    data.messages.forEach(m => {
                        appendMessage(m.message, m.sender === userSenderKey ? 'user' : 'bot');
                    });
                }
            }
        } catch {
            // Keep default greeting
        }
    };

    const isVoiceActive = () => [
        STATES.RequestingPermission,
        STATES.Connecting,
        STATES.Listening,
        STATES.Processing,
        STATES.Speaking,
        STATES.Reconnecting
    ].includes(voiceState);

    const setVoiceState = (next, customText) => {
        voiceState = next;
        if (voiceStateText) voiceStateText.textContent = customText || STATE_LABELS[next] || next;
        if (voiceStateBadge) {
            voiceStateBadge.className = 'badge ' + (
                next === STATES.Error ? 'bg-danger-subtle text-danger border border-danger-subtle' :
                next === STATES.Listening && !isMuted ? 'bg-success-subtle text-success border border-success-subtle' :
                next === STATES.Speaking ? 'bg-primary-subtle text-primary border border-primary-subtle' :
                'bg-light text-dark border'
            );
        }
        const active = [STATES.Connecting, STATES.Listening, STATES.Processing, STATES.Speaking, STATES.Reconnecting].includes(next);
        if (voiceStartBtn) voiceStartBtn.disabled = active || next === STATES.RequestingPermission;
        if (voiceMuteBtn) voiceMuteBtn.disabled = !active;
        if (voiceEndBtn) voiceEndBtn.disabled = !active;
        if (voiceLangSelect) voiceLangSelect.disabled = active || next === STATES.RequestingPermission;
    };

    const showVoiceError = (msg) => {
        if (!voiceError) return;
        voiceError.textContent = msg;
        voiceError.classList.remove('d-none');
    };

    const clearVoiceError = () => {
        if (!voiceError) return;
        voiceError.textContent = '';
        voiceError.classList.add('d-none');
    };

    const appendVoiceTranscript = (sender, text, id) => {
        if (!voiceTranscript || !text) return;
        if (id && seenSegments.has(id)) return;
        if (id) seenSegments.add(id);

        voiceTranscript.querySelector('[data-empty-hint]')?.remove();
        const div = document.createElement('div');
        div.className = `floating-msg floating-msg-${sender === 'user' ? 'user' : 'bot'}`;
        div.textContent = text;
        voiceTranscript.appendChild(div);
        voiceTranscript.scrollTop = voiceTranscript.scrollHeight;
    };

    const stopVoiceMedia = () => {
        if (micStream) {
            micStream.getTracks().forEach(t => t.stop());
            micStream = null;
        }
        if (voiceAudioHost) voiceAudioHost.innerHTML = '';
    };

    const notifyVoiceEnd = async (status = 'Completed', useKeepalive = false) => {
        if (!activeVoiceSession || sessionEndedNotified) return;
        sessionEndedNotified = true;
        const token = getCsrfToken();
        try {
            await fetch('/api/voice/end-session', {
                method: 'POST',
                keepalive: useKeepalive,
                headers: {
                    'Content-Type': 'application/json',
                    'RequestVerificationToken': token,
                    'X-CSRF-TOKEN': token
                },
                body: JSON.stringify({ sessionId: activeVoiceSession.sessionId, status })
            });
        } catch {
            // ignore network errors during teardown
        }
    };

    const endVoiceSession = async (status = 'Completed') => {
        if (room) {
            try { await room.disconnect(); } catch {}
            room = null;
        }
        stopVoiceMedia();
        await notifyVoiceEnd(status, false);
        activeVoiceSession = null;
        setVoiceState(STATES.Disconnected);
    };

    const ensureLiveKitSdk = () => {
        if (typeof window.LivekitClient !== 'undefined') return Promise.resolve();
        return new Promise((resolve, reject) => {
            const existing = document.querySelector('script[data-livekit-sdk]');
            if (existing) {
                existing.addEventListener('load', resolve, { once: true });
                existing.addEventListener('error', () => reject(new Error('Voice SDK failed to load.')), { once: true });
                return;
            }
            const script = document.createElement('script');
            script.src = 'https://cdn.jsdelivr.net/npm/livekit-client@2.11.4/dist/livekit-client.umd.min.js';
            script.dataset.livekitSdk = 'true';
            script.onload = resolve;
            script.onerror = () => reject(new Error('Voice streaming SDK could not be loaded.'));
            document.head.appendChild(script);
        });
    };

    const switchMode = async (mode) => {
        if (mode !== 'chat' && mode !== 'voice') return;
        if (mode === 'chat' && isVoiceActive()) {
            await endVoiceSession('Completed');
            historyLoaded = false;
        }
        activeMode = mode;
        sessionStorage.setItem(modeKey, mode);

        chatModeBtn?.classList.toggle('active', mode === 'chat');
        voiceModeBtn?.classList.toggle('active', mode === 'voice');
        chatModeBtn?.setAttribute('aria-selected', mode === 'chat' ? 'true' : 'false');
        voiceModeBtn?.setAttribute('aria-selected', mode === 'voice' ? 'true' : 'false');

        chatView?.classList.toggle('d-none', mode !== 'chat');
        voiceView?.classList.toggle('d-none', mode !== 'voice');

        if (mode === 'chat') {
            await loadHistoryOnce();
            input?.focus();
        }
    };

    const panelOpenKey = `${idKey}-open`;
    const voiceActiveKey = `${idKey}-voice-active`;
    const togglePanel = (open) => {
        const shouldOpen = typeof open === 'boolean' ? open : panel.classList.contains('d-none');
        panel.classList.toggle('d-none', !shouldOpen);
        document.body.classList.toggle('floating-buddy-open', shouldOpen);
        trigger.classList.toggle('d-none', shouldOpen);
        trigger.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
        sessionStorage.setItem(panelOpenKey, shouldOpen ? 'true' : 'false');
        if (shouldOpen) {
            switchMode(activeMode);
        } else {
            trigger.focus();
        }
    };

    if (sessionStorage.getItem(panelOpenKey) === 'true') {
        togglePanel(true);
    }
    confirmPendingNavigation();
    if (sessionStorage.getItem(voiceActiveKey) === 'true') {
        togglePanel(true);
        switchMode('voice').then(() => {
            voiceStartBtn?.click();
        });
    }

    trigger.addEventListener('click', () => togglePanel());
    closeBtn?.addEventListener('click', () => togglePanel(false));
    chatModeBtn?.addEventListener('click', () => switchMode('chat'));
    voiceModeBtn?.addEventListener('click', () => switchMode('voice'));

    panel.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            e.preventDefault();
            togglePanel(false);
        }
    });

    voiceStartBtn?.addEventListener('click', async () => {
        clearVoiceError();
        if (!navigator.mediaDevices?.getUserMedia) {
            setVoiceState(STATES.Error);
            showVoiceError('Microphone access is not supported in this browser. You can use Chat mode instead.');
            return;
        }

        setVoiceState(STATES.RequestingPermission);
        try {
            micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (err) {
            setVoiceState(STATES.Error, 'Microphone permission needed');
            showVoiceError(err?.name === 'NotFoundError'
                ? 'No microphone detected. Please connect a microphone or switch to Chat.'
                : 'Microphone permission was denied. Allow microphone access or switch to Chat.');
            return;
        }

        setVoiceState(STATES.Connecting);
        sessionEndedNotified = false;

        try {
            await ensureLiveKitSdk();
            const convId = await getConversationId();
            const token = getCsrfToken();

            const res = await fetch('/api/voice/session', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'RequestVerificationToken': token,
                    'X-CSRF-TOKEN': token
                },
                body: JSON.stringify({
                    voiceMode,
                    preferredLanguage: voiceLangSelect?.value || 'English',
                    conversationId: convId
                })
            });

            if (!res.ok) {
                const errJson = await res.json().catch(() => null);
                const errText = errJson?.errors ? Object.values(errJson.errors).flat().join(' ') : 'Could not start voice session.';
                throw new Error(errText);
            }

            activeVoiceSession = await res.json();
            if (activeVoiceSession.conversationId) {
                sessionStorage.setItem(idKey, activeVoiceSession.conversationId);
            }

            const { Room, RoomEvent } = window.LivekitClient;
            room = new Room({ adaptiveStream: true, dynacast: true });

            room.on(RoomEvent.TrackSubscribed, (track) => {
                if (track.kind === 'audio' && voiceAudioHost) {
                    const el = track.attach();
                    el.autoplay = true;
                    voiceAudioHost.appendChild(el);
                    setVoiceState(STATES.Speaking);
                }
            });

            room.on(RoomEvent.Reconnecting, () => setVoiceState(STATES.Reconnecting));
            room.on(RoomEvent.Reconnected, () => setVoiceState(STATES.Listening, isMuted ? 'Listening (muted)' : undefined));
            room.on(RoomEvent.Disconnected, () => {
                stopVoiceMedia();
                if (!isIntentionalNavigation) {
                    notifyVoiceEnd('Interrupted', false);
                }
                activeVoiceSession = null;
                setVoiceState(STATES.Disconnected);
            });

            room.on(RoomEvent.TranscriptionReceived, (segments, participant) => {
                const isLocal = participant?.identity === room?.localParticipant?.identity;
                for (const seg of segments) {
                    if (seg.final && seg.text) {
                        appendVoiceTranscript(isLocal ? 'user' : 'assistant', seg.text, seg.id);
                        setVoiceState(isLocal ? STATES.Processing : STATES.Listening);
                    }
                }
            });

            room.on(RoomEvent.DataReceived, (payloadBytes, _participant, _kind, topic) => {
                if (topic === 'approval_request') {
                    try {
                        const msg = JSON.parse(new TextDecoder().decode(payloadBytes));
                        if (msg?.task_id && msg?.capability_id) {
                            const pending = {
                                taskId: msg.task_id,
                                mode: 'approval',
                                approvalRequest: {
                                    taskId: msg.task_id,
                                    stepId: msg.step_id || 'step-1',
                                    capabilityId: msg.capability_id,
                                    description: msg.description || msg.capability_id,
                                    confirmationToken: msg.confirmation_token || null
                                },
                                conversationId: currentConvId
                            };
                            setPendingTask(pending);
                            renderApprovalCard(pending);
                            togglePanel(true);
                        }
                    } catch {
                        // ignore malformed approval payload
                    }
                    return;
                }
                if (topic !== 'navigation') return;
                try {
                    const msg = JSON.parse(new TextDecoder().decode(payloadBytes));
                    if (isApprovedNavRoute(msg?.route)) {
                        const navConvId = msg.conversationId || sessionStorage.getItem(idKey) || activeVoiceSession?.conversationId;
                        if (navConvId) sessionStorage.setItem(idKey, navConvId);
                        sessionStorage.setItem(panelOpenKey, 'true');
                        sessionStorage.setItem(pendingNavKey, JSON.stringify({
                            conversationId: navConvId || null,
                            route: msg.route,
                            routeKey: msg.routeKey || null,
                            taskId: msg.taskId || null,
                            correlationId: msg.correlationId || null,
                            inputSource: 'voice'
                        }));
                        isIntentionalNavigation = true;
                        window.location.assign(msg.route);
                    }
                } catch {
                    // ignore malformed navigation payload
                }
            });

            await room.connect(activeVoiceSession.liveKitUrl, activeVoiceSession.token);
            await room.localParticipant.setMicrophoneEnabled(true);
            isMuted = false;
            sessionStorage.setItem(voiceActiveKey, 'true');
            setVoiceState(STATES.Listening);
        } catch (err) {
            stopVoiceMedia();
            await notifyVoiceEnd('Failed', false);
            activeVoiceSession = null;
            setVoiceState(STATES.Error);
            showVoiceError(err?.message || 'Unable to connect to Voice Buddy. You can switch to Chat.');
        }
    });

    voiceMuteBtn?.addEventListener('click', async () => {
        if (!room) return;
        isMuted = !isMuted;
        try {
            await room.localParticipant.setMicrophoneEnabled(!isMuted);
            voiceMuteBtn.innerHTML = isMuted
                ? '<i class="bi bi-mic-mute-fill" aria-hidden="true"></i>'
                : '<i class="bi bi-mic-fill" aria-hidden="true"></i>';
            setVoiceState(voiceState, isMuted ? 'Listening (muted)' : undefined);
        } catch {
            showVoiceError('Could not toggle microphone.');
        }
    });

    voiceEndBtn?.addEventListener('click', () => {
        sessionStorage.removeItem(voiceActiveKey);
        endVoiceSession('Completed');
    });

    endConvBtn?.addEventListener('click', async () => {
        sessionStorage.removeItem(voiceActiveKey);
        if (isVoiceActive()) {
            await endVoiceSession('Completed');
        }
        const convId = sessionStorage.getItem(idKey);
        const token = getCsrfToken();
        try {
            const res = await fetch('/api/worker/buddy/end-conversation', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'RequestVerificationToken': token, 'X-CSRF-TOKEN': token },
                body: JSON.stringify({ conversationId: convId, sessionId: activeVoiceSession?.sessionId || null })
            });
            sessionStorage.removeItem(idKey);
            sessionStorage.removeItem(`${idKey}-pending-task`);
            sessionStorage.removeItem(pendingNavKey);
            if (res.ok) {
                const data = await res.json();
                if (data.nextConversationId) sessionStorage.setItem(idKey, data.nextConversationId);
            }
        } catch {
            sessionStorage.removeItem(idKey);
            sessionStorage.removeItem(`${idKey}-pending-task`);
            sessionStorage.removeItem(pendingNavKey);
        }
        historyLoaded = false;
        if (messages) {
            messages.innerHTML = '';
            appendMessage('Conversation ended. How can I help you next?', 'bot');
        }
        if (voiceTranscript) {
            voiceTranscript.innerHTML = '';
        }
        approvalCard?.classList.add('d-none');
        statusBanner?.classList.add('d-none');
    });

    // Release local mic/WebRTC on page navigation without terminating the logical conversation or VoiceSession.
    window.addEventListener('beforeunload', () => {
        isIntentionalNavigation = true;
        stopVoiceMedia();
        if (room) {
            try { room.disconnect(); } catch {}
        }
    });

    if (form && input && messages) {
        let isSending = false;
        const pendingKey = `${idKey}-pending-task`;

        const getPendingTask = () => {
            try { return JSON.parse(sessionStorage.getItem(pendingKey) || 'null'); } catch { return null; }
        };
        const setPendingTask = (task) => {
            if (!task) sessionStorage.removeItem(pendingKey);
            else sessionStorage.setItem(pendingKey, JSON.stringify(task));
        };

        const setStatusBanner = (text) => {
            if (!statusBanner) return;
            if (!text) {
                statusBanner.textContent = '';
                statusBanner.classList.add('d-none');
            } else {
                statusBanner.textContent = text;
                statusBanner.classList.remove('d-none');
            }
        };

        const renderApprovalCard = (pending) => {
            if (!approvalCard || !approvalTitle || !approvalDesc) return;
            if (!pending || pending.mode !== 'approval' || !pending.approvalRequest) {
                approvalCard.classList.add('d-none');
                return;
            }
            approvalTitle.textContent = `Confirm: ${pending.approvalRequest.capabilityId}`;
            approvalDesc.textContent = pending.approvalRequest.description || 'Please confirm this action.';
            approvalCard.classList.remove('d-none');
            if (confirmBtn) confirmBtn.disabled = false;
            if (cancelBtn) cancelBtn.disabled = false;
        };

        const handleWorkerResponse = (data, convId) => {
            if (data.conversationId) sessionStorage.setItem(idKey, data.conversationId);
            if (Array.isArray(data.progressEvents) && data.progressEvents.length > 0) {
                const last = data.progressEvents[data.progressEvents.length - 1];
                setStatusBanner(last.userFacingMessage || '');
            } else {
                setStatusBanner('');
            }

            if (data.requiresInformation) {
                setPendingTask({ taskId: data.taskId, mode: 'info', missingInformation: data.missingInformation || [], conversationId: convId });
                renderApprovalCard(null);
            } else if (data.requiresApproval && data.approvalRequest) {
                const pending = { taskId: data.taskId, mode: 'approval', approvalRequest: data.approvalRequest, conversationId: convId };
                setPendingTask(pending);
                renderApprovalCard(pending);
            } else {
                setPendingTask(null);
                renderApprovalCard(null);
                setStatusBanner('');
            }

            const replyText = data.reply || data.clarificationQuestion || data.buddyReply?.message;
            if (replyText) appendMessage(replyText, 'bot');

            if (isApprovedNavRoute(data.navigationRoute)) {
                const navConvId = data.conversationId || convId || sessionStorage.getItem(idKey);
                sessionStorage.setItem(panelOpenKey, 'true');
                sessionStorage.setItem(pendingNavKey, JSON.stringify({
                    conversationId: navConvId || null,
                    route: data.navigationRoute,
                    routeKey: data.navigationMetadata?.routeKey || null,
                    taskId: data.taskId || null,
                    correlationId: data.correlationId || null,
                    inputSource: 'text'
                }));
                isIntentionalNavigation = true;
                window.location.assign(data.navigationRoute);
            }
        };

        // Restore pending clarification/approval after browser refresh
        renderApprovalCard(getPendingTask());

        const submitApprovalDecision = async (approved) => {
            const pending = getPendingTask();
            if (!pending || pending.mode !== 'approval' || !pending.approvalRequest) return;
            if (confirmBtn) confirmBtn.disabled = true;
            if (cancelBtn) cancelBtn.disabled = true;
            setStatusBanner(approved ? 'Confirming action...' : 'Cancelling...');
            const token = getCsrfToken();

            try {
                const confToken = pending.approvalRequest.confirmationToken;
                if (confToken) {
                    const confRes = await fetch('/api/worker/actions/confirm', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'RequestVerificationToken': token, 'X-CSRF-TOKEN': token },
                        body: JSON.stringify({ confirmationToken: confToken, approved })
                    });
                    if (!confRes.ok) {
                        appendMessage('That confirmation expired or could not be verified. Please try again.', 'bot');
                        setPendingTask(null);
                        renderApprovalCard(null);
                        setStatusBanner('');
                        return;
                    }
                }

                const res = await fetch('/api/worker/buddy/resume-approval', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'RequestVerificationToken': token, 'X-CSRF-TOKEN': token },
                    body: JSON.stringify({
                        taskId: pending.taskId,
                        conversationId: pending.conversationId,
                        approved,
                        confirmationToken: confToken
                    })
                });
                if (res.ok) {
                    handleWorkerResponse(await res.json(), pending.conversationId);
                } else {
                    appendMessage('Could not complete that action right now.', 'bot');
                    setPendingTask(null);
                    renderApprovalCard(null);
                    setStatusBanner('');
                }
            } catch {
                appendMessage('Please check your connection and try again.', 'bot');
                if (confirmBtn) confirmBtn.disabled = false;
                if (cancelBtn) cancelBtn.disabled = false;
            }
        };

        confirmBtn?.addEventListener('click', () => submitApprovalDecision(true));
        cancelBtn?.addEventListener('click', () => submitApprovalDecision(false));

        const send = async () => {
            const text = input.value.trim();
            if (!text || isSending) return;
            isSending = true;

            appendMessage(text, 'user');
            input.value = '';
            input.style.height = 'auto';
            typing?.classList.remove('d-none');

            const token = getCsrfToken();
            try {
                const convId = await getConversationId();
                const pending = getPendingTask();

                let res;
                const endpoint = form.dataset.endpoint || '/api/worker/buddy/turn';
                const pageContext = window.MindCarePageContext ? window.MindCarePageContext.getContext() : null;
                if (pending && pending.mode === 'info' && pending.missingInformation?.length > 0 && pending.taskId?.startsWith('wf-')) {
                    const providedParams = {};
                    providedParams[pending.missingInformation[0]] = text;
                    res = await fetch('/api/worker/buddy/resume-info', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'RequestVerificationToken': token, 'X-CSRF-TOKEN': token },
                        body: JSON.stringify({ taskId: pending.taskId, conversationId: convId, providedParams })
                    });
                } else {
                    res = await fetch(endpoint, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'RequestVerificationToken': token, 'X-CSRF-TOKEN': token },
                        body: JSON.stringify({
                            message: text,
                            conversationId: convId,
                            clientMessageId: crypto.randomUUID ? crypto.randomUUID() : `msg-${Date.now()}`,
                            pageContext
                        })
                    });
                }

                const errOrOkData = await res.json().catch(() => null);
                if (res.ok && errOrOkData) {
                    handleWorkerResponse(errOrOkData, convId);
                } else if (errOrOkData && (errOrOkData.reply || errOrOkData.clarificationQuestion)) {
                    handleWorkerResponse(errOrOkData, convId);
                } else {
                    appendMessage("I couldn't process that request right now. Please try again in a moment.", 'bot');
                }
            } catch {
                appendMessage("I'm here with you. Please check your connection and try again.", 'bot');
            } finally {
                typing?.classList.add('d-none');
                isSending = false;
            }
        };

        form.addEventListener('submit', e => {
            e.preventDefault();
            send();
        });

        input.addEventListener('keydown', e => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                send();
            }
        });
    }
});
