// Una instancia por ventana. El panel se reconstruye al cambiar el chat, la captura no.
window.skyClawVoz = (() => {
    const buscar = selector => document.querySelector(selector);
    const sintesis = window.speechSynthesis;
    const revisar = 'Revisá el texto antes de enviarlo.';
    const faltaVoz = 'Instalá una voz local en español en Configuración de Windows > Hora e idioma > Voz.';
    let secuencia = 0;
    let dictado = null;
    let lectura = false;
    let frase = null;
    let esperaVoz = null;
    let mensaje = '';
    let mostrarPreparacion = false;
    let conexion;

    function actualizar() {
        if (window.socket && conexion !== window.socket) {
            conexion = window.socket;
            conexion.on('disconnect', cancelar);
        }
        const microfono = buscar('.sc-voz-microfono');
        if (!microfono) return;
        const grabando = dictado?.grabador?.state === 'recording';
        microfono.setAttribute('aria-pressed', String(!!dictado));
        microfono.querySelector('.sc-voz-accion').textContent = grabando ? 'Terminar' : dictado ? 'Cancelar' : 'Dictar';
        microfono.querySelector('.q-icon').textContent = grabando ? 'stop' : dictado ? 'close' : 'mic';
        const boton = buscar('.sc-voz-lectura');
        boton.setAttribute('aria-pressed', String(lectura));
        boton.querySelector('.q-icon').textContent = lectura ? 'volume_up' : 'volume_off';
        if (mensaje === revisar && !buscar('.sc-chat-input input')?.value) mensaje = '';
        buscar('.sc-voz-estado').textContent = mensaje;
        buscar('.sc-voz-preparar').hidden = !mostrarPreparacion;
    }

    function avisar(texto) {
        mensaje = texto;
        actualizar();
    }

    function liberar(toma) {
        clearTimeout(toma.limite);
        clearTimeout(toma.espera);
        if (toma.grabador?.state === 'recording') toma.grabador.stop();
        toma.flujo?.getTracks().forEach(pista => pista.stop());
        toma.flujo = null;
    }

    function finalizar(numero, texto, aviso, preparar = false) {
        if (numero !== dictado?.numero) return; // Respuesta tardía, cancelada o duplicada.
        const toma = dictado;
        dictado = null;
        mostrarPreparacion = preparar;
        liberar(toma);
        const campo = buscar('.sc-chat-input input');
        if (texto && campo) {
            // Se agrega al borrador actual, incluso si se editó durante el reconocimiento.
            campo.value = campo.value ? campo.value.trimEnd() + ' ' + texto : texto;
            campo.dispatchEvent(new Event('input', {bubbles: true}));
            campo.focus({preventScroll: true});
        }
        avisar(aviso || (texto ? revisar : ''));
    }

    function pulsar(emitir) {
        if (dictado) {
            if (dictado.grabador?.state === 'recording') dictado.grabador.stop();
            else finalizar(dictado.numero, '', 'Dictado cancelado.');
            return;
        }
        if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.OfflineAudioContext) {
            avisar('Abrí Sky-Claw en Edge o Chrome desde esta PC para usar el micrófono.');
            return;
        }
        cancelar();
        mostrarPreparacion = false;
        const numero = ++secuencia;
        dictado = {numero, espera: setTimeout(() => finalizar(numero, '', 'El micrófono no respondió.'), 10000)};
        avisar('Comprobando Whisper local…');
        emitir(numero);
    }

    // El navegador decodifica su propio formato. Al servidor sólo llega PCM16 mono a 16 kHz.
    async function codificar(blob, segundos) {
        const contexto = new OfflineAudioContext(1, 1, 16000);
        const audio = await contexto.decodeAudioData(await blob.arrayBuffer());
        const muestras = audio.getChannelData(0).subarray(0, segundos * 16000);
        const pcm = new DataView(new ArrayBuffer(muestras.length * 2));
        muestras.forEach((m, i) => pcm.setInt16(i * 2, Math.max(-32768, Math.min(32767, m * 32768)), true));
        const bytes = new Uint8Array(pcm.buffer);
        let resultado = '';
        for (let i = 0; i < bytes.length; i += 8192) {
            resultado += String.fromCharCode(...bytes.subarray(i, i + 8192));
        }
        return btoa(resultado);
    }

    async function grabar(numero, segundos) {
        const toma = dictado;
        if (numero !== toma?.numero) return null;
        clearTimeout(toma.espera);
        toma.espera = setTimeout(() => finalizar(numero, '', 'Se agotó el tiempo para dar permiso.'), 30000);
        avisar('Permití el uso del micrófono en esta ventana.');
        try {
            // Se interrumpe el altavoz antes de grabar. Los filtros de llamada deforman palabras cortas.
            toma.flujo = await navigator.mediaDevices.getUserMedia({
                audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false},
            });
            if (toma !== dictado) return null;
            clearTimeout(toma.espera);
            const grabador = toma.grabador = new MediaRecorder(toma.flujo);
            const partes = [];
            const sonido = await new Promise((resolve, reject) => {
                grabador.ondataavailable = evento => partes.push(evento.data);
                grabador.onerror = reject;
                grabador.onstop = () => resolve(new Blob(partes, {type: grabador.mimeType}));
                grabador.start();
                toma.limite = setTimeout(() => {
                    if (grabador.state === 'recording') grabador.stop();
                }, segundos * 1000);
                avisar('Grabando hasta ' + segundos + ' s. Tocá Terminar o presioná Esc para cancelar.');
            });
            if (toma !== dictado) return null;
            liberar(toma);
            avisar('Transcribiendo en esta PC…');
            const pcm = await codificar(sonido, segundos);
            if (toma !== dictado) return null;
            toma.espera = setTimeout(() => finalizar(numero, '', 'Whisper no respondió a tiempo.'), 60000);
            return pcm;
        } catch (error) {
            const aviso = error.name === 'NotAllowedError'
                ? 'Sin permiso para grabar. Habilitá el micrófono en el navegador y en Windows.'
                : 'No se pudo grabar. Revisá el micrófono y volvé a intentar.';
            finalizar(numero, '', aviso);
            return null;
        } finally {
            // También si el operador canceló mientras el navegador preguntaba por el permiso.
            if (toma.flujo) liberar(toma);
        }
    }

    function detenerLectura() {
        if (!frase) return;
        frase = null;
        sintesis.cancel();
    }

    function vozLocal() {
        const voces = sintesis.getVoices().filter(v => v.localService === true && /^es(?:[-_]|$)/i.test(v.lang));
        return voces.find(v => /^es[-_]AR$/i.test(v.lang)) || voces[0];
    }

    function leer(texto) {
        if (!lectura || dictado || document.hidden || !buscar('.sc-voz-lectura')) return;
        detenerLectura();
        const voz = vozLocal();
        if (!voz) {
            avisar(faltaVoz);
            return;
        }
        // Los motores de escritorio pueden cortar locuciones largas. Separar por palabras y no leer URL.
        const limpio = texto.replace(/https?:\/\/\S+/g, 'enlace').replace(/[*\x60#]+/g, '').trim();
        const partes = limpio.match(/.{1,180}(?:\s|$)|\S{1,180}/g) || [];
        function siguiente() {
            const parte = partes.shift();
            if (!parte) {
                frase = null;
                avisar('');
                return;
            }
            const actual = frase = new SpeechSynthesisUtterance(parte.trim());
            actual.voice = voz;
            actual.lang = voz.lang;
            actual.onend = () => { if (frase === actual) siguiente(); };
            actual.onerror = () => {
                if (frase !== actual) return;
                frase = null;
                avisar('No se pudo leer la respuesta. Revisá la voz en español de Windows.');
            };
            sintesis.speak(actual);
        }
        avisar('Leyendo en español. Esc para detener.');
        siguiente();
    }

    function alternar(emitir) {
        if (!sintesis || !window.SpeechSynthesisUtterance) {
            avisar('Este navegador no ofrece lectura en voz alta.');
            return;
        }
        if (lectura || esperaVoz !== null) {
            lectura = false;
            cancelarLectura();
            emitir(false);
            actualizar();
            return;
        }
        function activar() {
            esperaVoz = null;
            lectura = !!vozLocal();
            emitir(lectura);
            actualizar();
            if (lectura) leer('Lectura en español activada.');
            else if (!dictado) avisar(faltaVoz);
        }
        if (sintesis.getVoices().length) activar();
        else {
            // En Chromium la primera consulta puede devolver una lista vacía.
            if (!dictado) avisar('Buscando una voz en español…');
            esperaVoz = setTimeout(activar, 1000);
        }
    }

    function cancelarLectura() {
        clearTimeout(esperaVoz);
        esperaVoz = null;
        detenerLectura();
        if (!dictado) avisar('');
    }

    function cancelar() {
        if (frase || esperaVoz !== null) cancelarLectura();
        if (dictado) finalizar(dictado.numero, '', 'Dictado cancelado.');
    }
    window.addEventListener('keydown', e => { if (e.key === 'Escape') cancelar(); });
    window.addEventListener('pagehide', cancelar);
    document.addEventListener('visibilitychange', () => { if (document.hidden) cancelar(); });
    return {actualizar, pulsar, grabar, finalizar, alternar, leer, cancelar};
})();
