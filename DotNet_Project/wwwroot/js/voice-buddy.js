document.addEventListener('DOMContentLoaded', () => {
    const app = document.getElementById('voiceBuddyApp');
    if (!app) return;

    const voiceMode = app.dataset.voiceMode || 'ChildBuddy';
    const userRole = app.dataset.userRole || (voiceMode === 'ParentBuddy' ? 'Parent' : 'Child');
    const idKey = app.dataset.storageKey || (userRole === 'Parent' ? 'mindcare-parent-buddy-conversation-id' : 'mindcare-buddy-conversation-id');
    const panelOpenKey = `${idKey}-open`;
    const pendingNavKey = 'mindcare-pending-nav-confirm';
    const fallbackUrl = app.dataset.fallbackUrl || '/Child/Buddy';

    const CHILD_APPROVED_ROUTES = new Set([
        '/Child/Index', '/Child/Journal', '/Child/Mood', '/Child/MoodCheckIn',
        '/Child/Insights', '/Child/DailyInsights', '/Child/Relaxation',
        '/Assessment/Index', '/Child/Buddy', '/Child/VoiceBuddy'
    ]);
    const PARENT_APPROVED_ROUTES = new Set([
        '/Parent/Index', '/Parent/WeeklyInsights', '/Parent/DailyWellbeingSummary',
        '/Parent/Report', '/Parent/History', '/Parent/Buddy', '/Parent/VoiceBuddy',
        '/Parent/ChildDetails', '/Parent/DailyActivity'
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

    const startBtn = document.getElementById('voiceStartBtn');
    const muteBtn = document.getElementById('voiceMuteBtn');
    const endBtn = document.getElementById('voiceEndBtn');
    const langSelect = document.getElementById('voiceLanguageSelect');
    const childSelect = document.getElementById('voiceChildSelect');
    const outputSelect = document.getElementById('voiceOutputSelect');
    const stateBadge = document.getElementById('voiceStateBadge');
    const stateText = document.getElementById('voiceStateText');
    const avatarRing = document.getElementById('voiceAvatarRing');
    const levelFill = document.getElementById('voiceLevelFill');
    const errorBox = document.getElementById('voiceErrorBox');
    const transcriptEl = document.getElementById('voiceTranscript');
    const audioHost = document.getElementById('voiceAudioHost');

    const STATES = {
        Idle: 'Idle',
        RequestingPermission: 'RequestingPermission',
        Connecting: 'Connecting',
        Listening: 'Listening',
        Processing: 'Processing',
        Speaking: 'Speaking',
        Reconnecting: 'Reconnecting',
        Completed: 'Completed',
        Error: 'Error'
    };

    const STATE_LABELS = {
        Idle: 'Ready to start',
        RequestingPermission: 'Requesting microphone...',
        Connecting: 'Connecting securely...',
        Listening: 'Listening (mic active)',
        Processing: 'Thinking...',
        Speaking: 'Buddy is speaking',
        Reconnecting: 'Reconnecting...',
        Completed: 'Session ended',
        Error: 'Voice unavailable'
    };

    let currentState = STATES.Idle;
    let activeSession = null;
    let room = null;
    let micStream = null;
    let audioCtx = null;
    let levelTimer = null;
    let isMuted = false;
    let sessionEndedNotified = false;
    let isIntentionalNavigation = false;
    const seenSegmentIds = new Set();

    const getCsrfToken = () =>
        document.querySelector('input[name="__RequestVerificationToken"]')?.value || '';

    const resolveConversationId = async () => {
        let convId = sessionStorage.getItem(idKey);
        if (convId && convId.toLowerCase() === 'default') convId = null;
        if (!convId) {
            try {
                const res = await fetch('/api/worker/buddy/active-conversation');
                if (res.ok) {
                    const data = await res.json();
                    if (data?.hasActive && data.conversationId) {
                        convId = data.conversationId;
                    }
                }
            } catch {
                // server will allocate authoritative conversationId if null
            }
        }
        if (convId) sessionStorage.setItem(idKey, convId);
        return convId || null;
    };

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
                    inputSource: pendingNav.inputSource || 'voice'
                })
            });
            sessionStorage.removeItem(pendingNavKey);
            if (res.ok) {
                const confirmedData = await res.json().catch(() => null);
                if (confirmedData?.confirmationMessage) {
                    appendTranscript('assistant', confirmedData.confirmationMessage);
                }
            }
        } catch {
            sessionStorage.removeItem(pendingNavKey);
        }
    };

    const setState = (nextState, customText) => {
        currentState = nextState;
        if (stateText) {
            stateText.textContent = customText || STATE_LABELS[nextState] || nextState;
        }
        if (avatarRing) {
            avatarRing.classList.toggle('is-listening', nextState === STATES.Listening && !isMuted);
            avatarRing.classList.toggle('is-speaking', nextState === STATES.Speaking);
        }
        if (stateBadge) {
            stateBadge.className = 'voice-state-badge ' + (
                nextState === STATES.Error ? 'bg-danger-subtle text-danger' :
                nextState === STATES.Listening && !isMuted ? 'bg-success-subtle text-success' :
                nextState === STATES.Speaking ? 'bg-primary-subtle text-primary' :
                'bg-light text-dark border'
            );
        }
        const active = [STATES.Connecting, STATES.Listening, STATES.Processing, STATES.Speaking, STATES.Reconnecting].includes(nextState);
        if (startBtn) startBtn.disabled = active || nextState === STATES.RequestingPermission;
        if (muteBtn) muteBtn.disabled = !active;
        if (endBtn) endBtn.disabled = !active;
        if (langSelect) langSelect.disabled = active || nextState === STATES.RequestingPermission;
        if (childSelect) childSelect.disabled = active || nextState === STATES.RequestingPermission;
    };

    const showError = (msg) => {
        if (!errorBox) return;
        errorBox.textContent = msg;
        errorBox.classList.remove('d-none');
    };

    const clearError = () => {
        if (!errorBox) return;
        errorBox.textContent = '';
        errorBox.classList.add('d-none');
    };

    const appendTranscript = (sender, text, id) => {
        if (!transcriptEl || !text) return;
        if (id && seenSegmentIds.has(id)) return;
        if (id) seenSegmentIds.add(id);

        const emptyHint = transcriptEl.querySelector('[data-empty-hint]');
        if (emptyHint) emptyHint.remove();

        const row = document.createElement('div');
        row.className = `voice-msg ${sender === 'user' ? 'voice-msg-user' : 'voice-msg-assistant'}`;
        const bubble = document.createElement('div');
        bubble.className = 'voice-msg-bubble';
        bubble.textContent = text;
        const time = document.createElement('div');
        time.className = 'small text-muted mt-1';
        time.textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        row.appendChild(bubble);
        row.appendChild(time);
        transcriptEl.appendChild(row);
        transcriptEl.scrollTop = transcriptEl.scrollHeight;
    };

    const stopAudioResources = () => {
        if (levelTimer) {
            clearInterval(levelTimer);
            levelTimer = null;
        }
        if (levelFill) levelFill.style.width = '0%';
        if (micStream) {
            micStream.getTracks().forEach(t => t.stop());
            micStream = null;
        }
        if (audioCtx) {
            audioCtx.close().catch(() => {});
            audioCtx = null;
        }
        if (audioHost) audioHost.innerHTML = '';
    };

    const notifyEndSession = async (status = 'Completed', useKeepalive = false) => {
        if (!activeSession || sessionEndedNotified) return;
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
                body: JSON.stringify({
                    sessionId: activeSession.sessionId,
                    status
                })
            });
        } catch {
            // ignore network errors during teardown
        }
    };

    const populateOutputDevices = async () => {
        if (!outputSelect || !navigator.mediaDevices?.enumerateDevices) return;
        try {
            const devices = await navigator.mediaDevices.enumerateDevices();
            const outputs = devices.filter(d => d.kind === 'audiooutput');
            outputSelect.innerHTML = '<option value="">Default speaker</option>';
            outputs.forEach((d, idx) => {
                const opt = document.createElement('option');
                opt.value = d.deviceId;
                opt.textContent = d.label || `Speaker ${idx + 1}`;
                outputSelect.appendChild(opt);
            });
        } catch {
            // ignore
        }
    };

    const startLevelMeter = (stream) => {
        const AudioContextClass = window.AudioContext || window.webkitAudioContext;
        if (!AudioContextClass || !levelFill) return;
        try {
            audioCtx = new AudioContextClass();
            const source = audioCtx.createMediaStreamSource(stream);
            const analyser = audioCtx.createAnalyser();
            analyser.fftSize = 256;
            source.connect(analyser);
            const data = new Uint8Array(analyser.frequencyBinCount);
            levelTimer = setInterval(() => {
                if (isMuted || currentState === STATES.Idle || currentState === STATES.Completed) {
                    levelFill.style.width = '0%';
                    return;
                }
                analyser.getByteFrequencyData(data);
                const avg = data.reduce((a, b) => a + b, 0) / data.length;
                levelFill.style.width = `${Math.min(100, Math.round(avg * 1.6))}%`;
            }, 90);
        } catch {
            // ignore audio meter failures
        }
    };

    const endSession = async (status = 'Completed') => {
        if (room) {
            try { await room.disconnect(); } catch {}
            room = null;
        }
        stopAudioResources();
        await notifyEndSession(status, false);
        activeSession = null;
        setState(STATES.Completed);
        document.dispatchEvent(new CustomEvent('mindcare:voice-ended'));
    };

    startBtn?.addEventListener('click', async () => {
        clearError();
        if (!navigator.mediaDevices?.getUserMedia) {
            setState(STATES.Error);
            showError(`Your browser does not support microphone access here. You can use text Buddy instead (${fallbackUrl}).`);
            return;
        }
        if (typeof window.LivekitClient === 'undefined') {
            setState(STATES.Error);
            showError('Voice streaming SDK could not be loaded. Please check your network or use text Buddy.');
            return;
        }

        setState(STATES.RequestingPermission);
        try {
            micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (err) {
            setState(STATES.Error, 'Microphone permission needed');
            const msg = err?.name === 'NotFoundError'
                ? 'No microphone was detected. Please connect a microphone or use text Buddy.'
                : 'Microphone permission was denied. Allow microphone access in your browser settings, or use text Buddy.';
            showError(msg);
            return;
        }

        await populateOutputDevices();
        setState(STATES.Connecting);
        sessionEndedNotified = false;

        try {
            const token = getCsrfToken();
            const convId = await resolveConversationId();
            const payload = {
                voiceMode,
                preferredLanguage: langSelect?.value || 'English',
                conversationId: convId
            };
            if (childSelect && childSelect.value) {
                payload.childProfileId = Number(childSelect.value);
            }

            const res = await fetch('/api/voice/session', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'RequestVerificationToken': token,
                    'X-CSRF-TOKEN': token
                },
                body: JSON.stringify(payload)
            });

            if (!res.ok) {
                const errJson = await res.json().catch(() => null);
                const errText = errJson?.errors ? Object.values(errJson.errors).flat().join(' ') : 'Could not start voice session.';
                throw new Error(errText);
            }

            activeSession = await res.json();
            if (activeSession?.conversationId) {
                sessionStorage.setItem(idKey, activeSession.conversationId);
            }

            const { Room, RoomEvent } = window.LivekitClient;
            room = new Room({ adaptiveStream: true, dynacast: true });

            room.on(RoomEvent.TrackSubscribed, (track) => {
                if (track.kind === 'audio' && audioHost) {
                    const el = track.attach();
                    el.autoplay = true;
                    if (outputSelect?.value && typeof el.setSinkId === 'function') {
                        el.setSinkId(outputSelect.value).catch(() => {});
                    }
                    audioHost.appendChild(el);
                    setState(STATES.Speaking);
                }
            });

            room.on(RoomEvent.Reconnecting, () => setState(STATES.Reconnecting));
            room.on(RoomEvent.Reconnected, () => setState(isMuted ? STATES.Listening : STATES.Listening, isMuted ? 'Muted' : undefined));
            room.on(RoomEvent.Disconnected, () => {
                stopAudioResources();
                if (!isIntentionalNavigation) {
                    notifyEndSession('Interrupted', false);
                }
                setState(STATES.Completed);
            });

            room.on(RoomEvent.DataReceived, (bytes, _participant, _kind, topic) => {
                try {
                    const data = JSON.parse(new TextDecoder().decode(bytes));
                    if (topic === 'navigation') {
                        if (isApprovedNavRoute(data?.route)) {
                            const navConvId = data.conversationId || sessionStorage.getItem(idKey) || activeSession?.conversationId;
                            if (navConvId) sessionStorage.setItem(idKey, navConvId);
                            sessionStorage.setItem(panelOpenKey, 'true');
                            sessionStorage.setItem(pendingNavKey, JSON.stringify({
                                conversationId: navConvId || null,
                                route: data.route,
                                routeKey: data.routeKey || null,
                                taskId: data.taskId || null,
                                correlationId: data.correlationId || null,
                                inputSource: 'voice'
                            }));
                            isIntentionalNavigation = true;
                            window.location.assign(data.route);
                        }
                        return;
                    }
                    if (topic === 'text_fallback' && data.text) {
                        appendTranscript('assistant', data.text);
                    } else if (topic === 'capability_result' && window.MindCareChildCapabilities) {
                        const host = document.getElementById('voiceCapabilityHost');
                        if (host) {
                            window.MindCareChildCapabilities.render(host, data, {
                                getCsrfToken,
                                sessionId: activeSession?.sessionId || ''
                            });
                        }
                    }
                } catch {}
            });

            room.on(RoomEvent.TranscriptionReceived, (segments, participant) => {
                const isLocal = participant?.identity === room?.localParticipant?.identity;
                for (const seg of segments) {
                    if (seg.final && seg.text) {
                        appendTranscript(isLocal ? 'user' : 'assistant', seg.text, seg.id);
                        setState(isLocal ? STATES.Processing : STATES.Listening);
                    }
                }
            });

            await room.connect(activeSession.liveKitUrl, activeSession.token);
            await room.localParticipant.setMicrophoneEnabled(true);
            startLevelMeter(micStream);
            isMuted = false;
            setState(STATES.Listening);
        } catch (err) {
            stopAudioResources();
            await notifyEndSession('Failed', false);
            activeSession = null;
            setState(STATES.Error);
            showError(err?.message || 'Unable to connect to Voice Buddy. You can continue in text Buddy.');
        }
    });

    muteBtn?.addEventListener('click', async () => {
        if (!room) return;
        isMuted = !isMuted;
        try {
            await room.localParticipant.setMicrophoneEnabled(!isMuted);
            muteBtn.innerHTML = isMuted
                ? '<i class="bi bi-mic-mute-fill me-1"></i> Unmute'
                : '<i class="bi bi-mic-fill me-1"></i> Mute';
            setState(currentState, isMuted ? 'Microphone muted' : undefined);
        } catch {
            showError('Could not toggle microphone.');
        }
    });

    outputSelect?.addEventListener('change', () => {
        if (!audioHost) return;
        audioHost.querySelectorAll('audio').forEach(el => {
            if (typeof el.setSinkId === 'function' && outputSelect.value) {
                el.setSinkId(outputSelect.value).catch(() => {});
            }
        });
    });

    endBtn?.addEventListener('click', () => endSession('Completed'));

    // Release local mic/WebRTC on page navigation without terminating the logical VoiceSession.
    window.addEventListener('beforeunload', () => {
        isIntentionalNavigation = true;
        stopAudioResources();
        if (room) {
            try { room.disconnect(); } catch {}
        }
    });

    confirmPendingNavigation();
    setState(STATES.Idle);
});
