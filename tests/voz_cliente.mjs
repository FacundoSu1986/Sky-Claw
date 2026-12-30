// El navegador se simula en los bordes. Se ejecuta el mismo JS que usa la ventana de NiceGUI.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const script = readFileSync(new URL('../sky_claw/app/gui/assets/voz.js', import.meta.url), 'utf8');
const argentina = {lang: 'es-AR', localService: true};
const local = {lang: 'es-ES', localService: true};
const nube = {lang: 'es-AR', localService: false};

function ventana(voces = [nube, local, argentina]) {
    const eventos = [], leidos = [], temporizadores = new Map(), listeners = {};
    const nodos = {};
    function nodo(selector) {
        return nodos[selector] ??= {
            value: '', textContent: '', focus() {},
            setAttribute(attr, valor) { this[attr] = String(valor); },
            dispatchEvent(e) { eventos.push(e.type); },
            querySelector: nodo,
        };
    }
    const pista = {cerrada: false, stop() { this.cerrada = true; }};
    const flujo = {getTracks: () => [pista]};
    const microfono = {getUserMedia: async opciones => {microfono.opciones = opciones; return flujo;}};
    const registrar = (nombre, callback) => { listeners[nombre] = callback; };
    let cancelaciones = 0;
    class Grabador {
        start() { this.state = 'recording'; }
        stop() {
            this.state = 'inactive';
            this.ondataavailable({data: new Blob(['ejemplo'])});
            this.onstop();
        }
    }
    class Sonido {
        constructor(_canales, _longitud, frecuencia) { assert.equal(frecuencia, 16000); }
        async decodeAudioData() { return {getChannelData: () => new Float32Array([1, -1, 0, 0.5])}; }
    }
    const navegador = {socket: {on: registrar},
        speechSynthesis: {
            getVoices: () => voces, speak: frase => leidos.push(frase),
            cancel: () => cancelaciones++, addEventListener: registrar, removeEventListener() {},
        },
        SpeechSynthesisUtterance: class {constructor(text) {this.text = text;}},
        document: {querySelector: nodo, addEventListener: registrar, hidden: false},
        navigator: {mediaDevices: microfono}, addEventListener: registrar,
        setTimeout(fn, ms) { temporizadores.set(ms, fn); return ms; },
        clearTimeout(ms) { temporizadores.delete(ms); },
        MediaRecorder: Grabador, OfflineAudioContext: Sonido, Blob, Event, btoa,
    };
    vm.runInNewContext(script, {...navegador, window: navegador});
    const voz = navegador.skyClawVoz;
    voz.actualizar();
    return {
        voz, leidos, eventos, pista, flujo, microfono, listeners, temporizadores, preparar: nodo('.sc-voz-preparar'),
        cancelaciones: () => cancelaciones, campo: nodo('.sc-chat-input input'), estado: nodo('.sc-voz-estado'),
    };
}

test('la lectura requiere activación, elige la voz argentina local y se puede silenciar', () => {
    const {voz, leidos, cancelaciones} = ventana();
    voz.leer('Anterior');
    assert.equal(leidos.length, 0);
    const activaciones = [];
    voz.alternar(valor => activaciones.push(valor));
    assert.deepEqual(activaciones, [true]);
    voz.leer('Revisé los conflictos.');
    const frase = leidos.at(-1);
    assert.equal(frase.voice, argentina);
    assert.equal(frase.lang, 'es-AR');
    assert.equal(frase.text, 'Revisé los conflictos.');
    const antes = cancelaciones();
    voz.alternar(valor => activaciones.push(valor));
    assert.deepEqual(activaciones, [true, false]);
    assert.ok(cancelaciones() > antes);
    const n = leidos.length;
    voz.leer('Ya no se lee');
    assert.equal(leidos.length, n);
});

test('prefiere cualquier español local a una voz argentina en la nube', () => {
    const {voz, leidos} = ventana([nube, local]);
    voz.alternar(() => {});
    voz.leer('Hola');
    assert.equal(leidos.at(-1).voice, local);
});

test('una respuesta larga se lee por partes, sin URL y sin reanudar después de Esc', () => {
    const {voz, leidos, listeners} = ventana();
    voz.alternar(() => {});
    voz.leer('**Consultá** https://ejemplo.invalid/privado ' + 'Más información. '.repeat(40));
    const primera = leidos.at(-1);
    assert.match(primera.text, /^Consultá enlace /);
    assert.ok(primera.text.length <= 180);
    primera.onend();
    const segunda = leidos.at(-1);
    assert.notEqual(primera, segunda);
    listeners.keydown({key: 'Escape'});
    segunda.onend();
    assert.equal(leidos.at(-1), segunda);
});

test('sin español instalado nunca usa una voz remota o de otro idioma', () => {
    const {voz, leidos, estado} = ventana([nube, {lang: 'en-US', localService: true}]);
    const activaciones = [];
    voz.alternar(valor => activaciones.push(valor));
    assert.deepEqual(activaciones, [false]);
    voz.leer('Dato privado');
    assert.equal(leidos.length, 0);
    assert.match(estado.textContent, /español/);
});

test('la primera lista de voces vacía permite cargar la voz o cancelar sin activarla', () => {
    const voces = [], activaciones = [];
    const {voz, leidos, temporizadores, listeners} = ventana(voces);
    voz.alternar(valor => activaciones.push(valor));
    listeners.keydown({key:'Escape'});
    assert.equal(temporizadores.size, 0);
    assert.equal(leidos.length, 0);
    voz.alternar(valor => activaciones.push(valor));
    voces.push(local);
    temporizadores.get(1000)();
    assert.equal(leidos[0].voice, local);
    assert.deepEqual(activaciones, [true]);
});

test('el segundo toque libera el micrófono y el borrador se completa sin enviar', async () => {
    const {voz, campo, eventos, pista, leidos, microfono} = ventana();
    voz.alternar(() => {});
    let id;
    voz.pulsar(n => {id = n;});
    const grabacion = voz.grabar(id, 20);
    await new Promise(resolve => setImmediate(resolve));
    const n = leidos.length;
    voz.leer('Esto no se graba');
    assert.equal(leidos.length, n);
    voz.pulsar(() => assert.fail('no debe iniciar otra captura'));
    const audio = await grabacion;
    assert.equal(microfono.opciones.audio.echoCancellation, false);
    assert.equal(microfono.opciones.audio.noiseSuppression, false);
    assert.equal(pista.cerrada, true);
    assert.deepEqual([...Buffer.from(audio, 'base64')], [255, 127, 0, 128, 0, 0, 0, 64]);
    campo.value = 'Ya escrito';
    voz.finalizar(id, 'y dictado', '');
    voz.finalizar(id, 'duplicado', '');
    assert.equal(campo.value, 'Ya escrito y dictado');
    assert.deepEqual(eventos, ['input']);
});

test('salir del panel corta el micrófono y no agrega respuestas tardías', async () => {
    const {voz, pista, campo} = ventana();
    let id;
    voz.pulsar(n => {id = n;});
    const grabacion = voz.grabar(id, 20);
    await new Promise(resolve => setImmediate(resolve));
    voz.cancelar();
    assert.equal(await grabacion, null);
    assert.equal(pista.cerrada, true);
    voz.finalizar(id, 'de otra charla', '');
    assert.equal(campo.value, '');
});

test('enviar el borrador sin altavoz retira el aviso de revisión al repintar', () => {
    const {voz, campo, estado} = ventana();
    voz.pulsar(n => voz.finalizar(n, '¿Hay conflictos?', ''));
    assert.match(estado.textContent, /Revisá/);
    campo.value = '';
    voz.actualizar();
    assert.equal(estado.textContent, '');
});

test('Escape durante el permiso descarta incluso un micrófono que llega tarde', async () => {
    const {voz, microfono, flujo, listeners, campo, pista} = ventana();
    let permiso, id;
    microfono.getUserMedia = () => new Promise(resolve => {permiso = resolve;});
    voz.pulsar(n => {id = n;});
    const grabacion = voz.grabar(id, 20);
    listeners.keydown({key: 'Escape'});
    permiso(flujo);
    assert.equal(await grabacion, null);
    assert.equal(pista.cerrada, true);
    voz.finalizar(id, 'texto tardío', '');
    assert.equal(campo.value, '');
});

test('permiso denegado, borrador intacto y posibilidad de volver a intentar', async () => {
    const {voz, microfono, campo, estado} = ventana();
    campo.value = 'Prueba';
    microfono.getUserMedia = async () => {throw {name: 'NotAllowedError'};};
    let id;
    voz.pulsar(n => {id = n;});
    assert.equal(await voz.grabar(id, 20), null);
    assert.match(estado.textContent, /permiso/i);
    assert.equal(campo.value, 'Prueba');
    let nuevo;
    voz.pulsar(n => {nuevo = n;});
    assert.ok(nuevo > id);
});

test('la grabación tiene un límite y un resultado cancelado no pisa al siguiente', async () => {
    const {voz, temporizadores, campo, listeners, pista} = ventana();
    let id;
    voz.pulsar(n => {id = n;});
    const grabacion = voz.grabar(id, 20);
    await new Promise(resolve => setImmediate(resolve));
    temporizadores.get(20000)();
    assert.ok(await grabacion);
    assert.equal(pista.cerrada, true);
    listeners.keydown({key: 'Escape'});
    let nuevo;
    voz.pulsar(n => {nuevo = n;});
    voz.finalizar(id, 'descartado', '');
    voz.finalizar(nuevo, 'correcto', '');
    assert.equal(campo.value, 'correcto');
});

test('una instalación ausente ofrece el preparador, el siguiente dictado limpia el aviso', () => {
    const {voz, preparar} = ventana();
    let id;
    voz.pulsar(n => {id = n;});
    voz.finalizar(id, '', 'PrepararVoz.ps1', true);
    assert.equal(preparar.hidden, false);
    voz.pulsar(n => {id = n;});
    assert.equal(preparar.hidden, true);
});

test('al desconectarse la ventana se libera la pista sin entregar audio', async () => {
    const {voz, listeners, pista} = ventana();
    let id;
    voz.pulsar(n => {id = n;});
    const grabacion = voz.grabar(id, 20);
    await new Promise(resolve => setImmediate(resolve));
    listeners.disconnect();
    assert.equal(await grabacion, null);
    assert.equal(pista.cerrada, true);
});
