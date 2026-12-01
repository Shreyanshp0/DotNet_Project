// Chat / Voice switch on the full Buddy pages.
document.addEventListener('DOMContentLoaded', () => {
    const chat = document.getElementById('buddyShell');
    const voice = document.getElementById('voiceBuddyApp');
    const buttons = document.querySelectorAll('[data-buddy-mode]');
    if (!chat || !voice || !buttons.length) return;

    const chatChild = document.getElementById('parentBuddyChildSelect');
    const voiceChild = document.getElementById('voiceChildSelect');
    const params = new URLSearchParams(window.location.search);

    // Parent: honour ?childId=, otherwise preselect an only child so answers use the report.
    if (chatChild) {
        const wanted = params.get('childId');
        const options = Array.from(chatChild.options).filter(o => o.value);
        if (options.some(o => o.value === wanted)) chatChild.value = wanted;
        else if (options.length === 1) chatChild.value = options[0].value;
        if (voiceChild) {
            voiceChild.value = chatChild.value;
            chatChild.addEventListener('change', () => { voiceChild.value = chatChild.value; });
            voiceChild.addEventListener('change', () => { chatChild.value = voiceChild.value; });
        }
    }

    const show = mode => {
        const isVoice = mode === 'voice';
        const end = document.getElementById('voiceEndBtn');
        if (!isVoice && end && !end.disabled) end.click();
        chat.classList.toggle('d-none', isVoice);
        voice.classList.toggle('d-none', !isVoice);
        document.querySelectorAll('[data-chat-only]').forEach(el => el.classList.toggle('d-none', isVoice));
        buttons.forEach(b => {
            const active = b.dataset.buddyMode === mode;
            b.classList.toggle('btn-primary', active);
            b.classList.toggle('btn-outline-primary', !active);
            b.setAttribute('aria-pressed', String(active));
        });
    };

    buttons.forEach(b => b.addEventListener('click', () => show(b.dataset.buddyMode)));
    show(params.get('mode') === 'voice' ? 'voice' : 'chat');
});
