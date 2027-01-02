"use strict";

/**
 * Regresión SEC-12: allowlist estricto del gateway Telegram en Node (telegram_gateway.js).
 *
 * Exige que solo mensajes directos del operador configurado en su chat privado
 * (`chat.type === "private"` y `chat.id === ALLOWED_USER_ID`), sin señales de
 * reenvío ni canal externo (`forward_origin`, `forward_date`, `via_bot`,
 * `sender_chat`, `external_reply`, `reply_to_message` reenviado, etc.), lleguen
 * al daemon o consuman cuota de rate-limit.
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ENTRADA = path.resolve(__dirname, "../telegram_gateway.js");
const OPERADOR = 123456789;
const TERCERO = 987654321;
const TOKEN_WS = "token-ws-sec12-test";

function cargarGateway() {
    let handlerTexto = null;
    let handlerConexion = null;

    class BotFalso {
        constructor(_token) {
            this.api = {
                sendMessage: async () => {},
            };
        }
        on(evento, cb) {
            if (evento === "message:text") {
                handlerTexto = cb;
            }
        }
        catch() {}
        start() {}
    }

    class WSSFalso {
        constructor(opciones) {
            this.opciones = opciones;
        }
        on(evento, cb) {
            if (evento === "connection") {
                handlerConexion = cb;
            }
        }
    }

    const modulos = {
        grammy: { Bot: BotFalso },
        ws: { WebSocketServer: WSSFalso },
        dotenv: { config: () => {} },
    };
    const requireReal = require("module").createRequire(ENTRADA);

    const contexto = {
        require: (nombre) => modulos[nombre] ?? requireReal(nombre),
        __dirname: path.dirname(ENTRADA),
        Buffer,
        console: { log: () => {}, warn: () => {}, error: () => {} },
        process: {
            env: {
                TELEGRAM_BOT_TOKEN: "1:token-falso",
                ALLOWED_USER_ID: String(OPERADOR),
                WS_AUTH_TOKEN: TOKEN_WS,
            },
            exit: (codigo) => {
                throw new Error(`process.exit(${codigo})`);
            },
            on: () => {},
        },
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
    };

    vm.runInNewContext(fs.readFileSync(ENTRADA, "utf8"), contexto, { filename: ENTRADA });
    assert.equal(typeof handlerTexto, "function");
    assert.equal(typeof handlerConexion, "function");
    return { handlerTexto, handlerConexion };
}

async function conectarDaemon(handlerConexion) {
    const enviados = [];
    const ws = {
        readyState: 1,
        _handlers: {},
        on(evento, cb) {
            this._handlers[evento] = cb;
            return this;
        },
        send: (raw) => enviados.push(JSON.parse(raw)),
        close: () => {},
    };
    handlerConexion(ws, { socket: { remoteAddress: "127.0.0.1" } });
    await ws._handlers.message(JSON.stringify({ type: "auth", token: TOKEN_WS }));
    assert.ok(enviados.some((m) => m.type === "auth_success"));
    return enviados;
}

function armarCtx({ from, chat, texto = "hola", extra = {} }) {
    const respuestas = [];
    return {
        ctx: {
            from,
            chat,
            message: {
                message_id: 1,
                date: 1700000000,
                text: texto,
                from,
                chat,
                ...extra,
            },
            reply: async (msg) => {
                respuestas.push(msg);
            },
        },
        respuestas,
    };
}

test("SEC-12: acepta mensaje directo del operador en chat privado limpio", async () => {
    const { handlerTexto, handlerConexion } = cargarGateway();
    const enviados = await conectarDaemon(handlerConexion);
    const operador = { id: OPERADOR, is_bot: false, first_name: "Operador" };
    const privado = { id: OPERADOR, type: "private" };

    const { ctx } = armarCtx({
        from: operador,
        chat: privado,
        texto: "estado del orden",
        extra: {
            reply_to_message: {
                message_id: 9,
                date: 1700000000,
                chat: privado,
                from: { id: 777, is_bot: true, first_name: "SkyClawBot" },
                text: "listo",
            },
        },
    });
    await handlerTexto(ctx);

    const comandos = enviados.filter((m) => m.type === "command" && m.action === "raw_text");
    assert.equal(comandos.length, 1);
    assert.equal(comandos[0].payload.text, "estado del orden");
});

test("SEC-12: rechaza grupos, supergrupos, chat.id distinto y remitentes bot o terceros", async () => {
    const { handlerTexto, handlerConexion } = cargarGateway();
    const enviados = await conectarDaemon(handlerConexion);
    const operador = { id: OPERADOR, is_bot: false, first_name: "Operador" };
    const tercero = { id: TERCERO, is_bot: false, first_name: "Tercero" };

    const rechazados = [
        armarCtx({ from: operador, chat: { id: -100999888, type: "supergroup" } }),
        armarCtx({ from: operador, chat: { id: -100111222, type: "group" } }),
        armarCtx({ from: operador, chat: { id: OPERADOR, type: "channel" } }),
        armarCtx({ from: operador, chat: { id: OPERADOR } }),
        armarCtx({ from: operador, chat: { id: TERCERO, type: "private" } }),
        armarCtx({ from: { id: OPERADOR, is_bot: true }, chat: { id: OPERADOR, type: "private" } }),
        armarCtx({ from: tercero, chat: { id: OPERADOR, type: "private" } }),
    ];

    for (const { ctx, respuestas } of rechazados) {
        await handlerTexto(ctx);
        assert.deepEqual(respuestas, []);
    }

    const comandos = enviados.filter((m) => m.type === "command");
    assert.equal(comandos.length, 0);
});

test("SEC-12: rechaza todas las señales de reenvío y canal externo (directas y en reply_to_message)", async () => {
    const { handlerTexto, handlerConexion } = cargarGateway();
    const enviados = await conectarDaemon(handlerConexion);
    const operador = { id: OPERADOR, is_bot: false, first_name: "Operador" };
    const privado = { id: OPERADOR, type: "private" };

    const extras = [
        { forward_origin: { type: "user", date: 1700000000, sender_user: { id: TERCERO } } },
        { forward_date: 1700000000 },
        { forward_from: { id: TERCERO } },
        { forward_from_chat: { id: -1001, type: "channel" } },
        { forward_from_message_id: 5 },
        { forward_sender_name: "Anon" },
        { is_automatic_forward: true },
        { external_reply: { origin: { type: "channel", date: 1700000000 } } },
        { sender_chat: { id: -1002, type: "channel" } },
        { business_connection_id: "biz-1" },
        { via_bot: { id: 555, is_bot: true } },
        { sender_business_bot: { id: 556, is_bot: true } },
        { reply_to_message: { message_id: 2, forward_origin: { type: "hidden_user", date: 1700000000 } } },
        {
            reply_to_message: {
                message_id: 3,
                reply_to_message: { message_id: 2, via_bot: { id: 555, is_bot: true } },
            },
        },
    ];

    // Más de RATE_LIMIT_BURST (10) rechazos: tampoco deben agotar el bucket del operador.
    for (const extra of extras) {
        const { ctx, respuestas } = armarCtx({ from: operador, chat: privado, extra });
        await handlerTexto(ctx);
        assert.deepEqual(respuestas, []);
    }

    assert.equal(enviados.filter((m) => m.type === "command").length, 0);

    // El operador sigue pudiendo enviar un mensaje limpio sin haber perdido tokens de rate-limit.
    const { ctx: limpio } = armarCtx({ from: operador, chat: privado, texto: "mensaje legítimo" });
    await handlerTexto(limpio);
    assert.equal(enviados.filter((m) => m.type === "command").length, 1);
});
