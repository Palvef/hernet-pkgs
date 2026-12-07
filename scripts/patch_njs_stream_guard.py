#!/usr/bin/env python3
"""Add synchronous byte-count guards that preserve Stream proxy backpressure."""
from pathlib import Path
import sys

p = Path(sys.argv[1]) / 'nginx/ngx_stream_js_module.c'
s = p.read_text()
if '#define NGX_JS_STREAM_GUARD' in s:
    raise SystemExit('stream guard patch already applied')

def replace(old, new, count=1):
    global s
    assert s.count(old) == count, old[:100]
    s = s.replace(old, new, 1)

replace('typedef struct ngx_stream_js_ctx_s  ngx_stream_js_ctx_t;', '#define NGX_JS_STREAM_GUARD  8\n\ntypedef struct ngx_stream_js_ctx_s  ngx_stream_js_ctx_t;')
replace('    ngx_int_t               status;', '    ngx_int_t               status;\n    size_t                  guard_bytes;')
replace('    unsigned                preread_send:1;', '    unsigned                preread_send:1;\n    unsigned                byte_guard:1;')
replace('''        {
            ngx_string("downstream"),
            NGX_JS_BUFFER,
            NGX_JS_EVENT_DOWNLOAD,
        },''', '''        {
            ngx_string("downstream"),
            NGX_JS_BUFFER,
            NGX_JS_EVENT_DOWNLOAD,
        },

        {
            ngx_string("downstreamGuard"),
            NGX_JS_STREAM_GUARD,
            NGX_JS_EVENT_DOWNLOAD,
        },''', 2)
replace('if (type != NGX_JS_UNSET && type != events[i].data_type) {', 'if (type != NGX_JS_UNSET && type != NGX_JS_STREAM_GUARD\n            && events[i].data_type != NGX_JS_STREAM_GUARD\n            && type != events[i].data_type)\n        {', 2)
replace('''    uintptr_t          flags;
    ngx_connection_t  *c;''', '''    uintptr_t          flags;
    double             allowed;
    njs_opaque_value_t result;
    ngx_connection_t  *c;''', 2)
replace('''    p = ngx_pnalloc(c->pool, len);''', '''    if (event->data_type == NGX_JS_STREAM_GUARD) {
        njs_value_number_set(njs_value_arg(&ctx->args[1]), len);
        njs_value_boolean_set(njs_value_arg(&ctx->args[2]), b && b->last_buf);
        ctx->byte_guard = 1;
        ret = njs_vm_invoke(vm, njs_value_function(njs_value_arg(&event->function)),
                            njs_value_arg(&ctx->args[1]), 2, njs_value_arg(&result));
        ctx->byte_guard = 0;
        if (ret != NJS_OK) {
            goto error;
        }
        ctx->guard_bytes = len;
        if (!njs_value_is_undefined(njs_value_arg(&result))) {
            if (!njs_value_is_number(njs_value_arg(&result))) {
                njs_vm_type_error(vm, "byte guard must return a synchronous byte count");
                goto error;
            }
            allowed = njs_value_number(njs_value_arg(&result));
            if (!(allowed >= 0 && allowed <= len) || allowed != (size_t) allowed) {
                njs_vm_range_error(vm, "invalid byte guard allowance");
                goto error;
            }
            ctx->guard_bytes = (size_t) allowed;
        }
        return NGX_OK;
    }

    p = ngx_pnalloc(c->pool, len);''')
# Guard callbacks inspect lengths only. Original buffers stay in the proxy's
# busy chain until the client consumes them, bounding both memory and work.
replace('''        if (njs_value_is_function(njs_value_arg(&event->function))) {
            rc = ngx_stream_js_run_event''', '''        if (event->data_type == NGX_JS_STREAM_GUARD) {
            rc = ngx_stream_js_run_event(s, ctx, event, from_upstream);
            if (rc != NGX_OK) { return NGX_ERROR; }
            if (ctx->guard_bytes < (size_t) (ctx->buf->last - ctx->buf->pos)) {
                ctx->buf->last = ctx->buf->pos + ctx->guard_bytes;
                ctx->buf->last_buf = 1;
                ctx->buf->flush = 1;
                s->upstream->peer.connection->read->eof = 1;
                s->upstream->peer.connection->read->ready = 0;
                if (s->upstream->peer.connection->read->active
                    && ngx_del_event(s->upstream->peer.connection->read,
                                     NGX_READ_EVENT, 0) != NGX_OK)
                {
                    return NGX_ERROR;
                }
            }
            cl = ngx_alloc_chain_link(s->connection->pool);
            if (cl == NULL) { return NGX_ERROR; }
            cl->buf = ctx->buf;
            *ctx->last_out = cl;
            ctx->last_out = &cl->next;

        } else if (njs_value_is_function(njs_value_arg(&event->function))) {
            rc = ngx_stream_js_run_event''')
# Restrict replacement to the njs engine; QuickJS is disabled in these packages.
pos=s.index('ngx_stream_js_ext_send(njs_vm_t *vm, njs_value_t *args, njs_uint_t nargs,', s.index('static njs_int_t\nngx_stream_js_ext_send'))
head,tail=s[:pos],s[pos:]
old='    if (!ctx->filter && !ctx->preread) {'
assert old in tail
tail=tail.replace(old,'''    if (ctx->byte_guard) {
        njs_vm_type_error(vm, "cannot send inside a byte guard");
        return NJS_ERROR;
    }

'''+old,1)
s=head+tail
p.write_text(s)
print('Applied Stream byte guard patch')
