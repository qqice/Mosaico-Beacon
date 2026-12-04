"""Pinned project-local IDF SPI cleanup compatibility TU; never edits the SDK."""
from pathlib import Path
import argparse
import hashlib
import os
import re

SOURCE_SHA256 = '51bdac6264b48c8215e768fdd46a2e7708d44257177455d44665bf1a857654e1'
IDF62_SOURCE_SHA256 = '062a23a46ac6ec728caab2866493626b230269b31a6bfb8bb7b79a6f1c43c4f8'
SOURCE_REL = Path('components/esp_driver_spi/src/gpspi/spi_master.c')
RX_COPY_GUARDS = {
    SOURCE_SHA256: 'trans_buf->buffer_to_rcv != orig_rx_buffer',  # v6.1
    # v6.1.1 already adds the null guard; it still copies on abort without copy_rx.
    'a1c65d5f9ac3338a146ff5c3cb191b2eab0986bc885acefe36a29e3dd62f9c59':
        'trans_buf->buffer_to_rcv && trans_buf->buffer_to_rcv != orig_rx_buffer',
}


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError('SPI compatibility anchor count != 1: ' + old)
    return source.replace(old, new, 1)


def patch_source(source, rx_guard=RX_COPY_GUARDS[SOURCE_SHA256]):
    # One definition, five calls. Fail closed even if a future SDK has new callers.
    if len(re.findall(r'\buninstall_priv_desc\s*\(', source)) != 6:
        raise ValueError('unexpected uninstall_priv_desc definition/call count')
    source = once(source,
        'void uninstall_priv_desc(spi_trans_priv_t* trans_buf)',
        'void uninstall_priv_desc(spi_trans_priv_t* trans_buf, bool copy_rx)')
    source = once(source,
        f'    if ({rx_guard}) {{\n'
        '        memcpy(orig_rx_buffer, trans_buf->buffer_to_rcv, (trans_desc->rxlength + 7) / 8);',
        '    if (trans_buf->buffer_to_rcv != NULL && trans_buf->buffer_to_rcv != orig_rx_buffer) {\n'
        '        if (copy_rx) {\n'
        '            memcpy(orig_rx_buffer, trans_buf->buffer_to_rcv, (trans_desc->rxlength + 7) / 8);\n'
        '        }')
    source = once(source, 'uninstall_priv_desc(priv_desc);', 'uninstall_priv_desc(priv_desc, false);')
    source = once(source, 'clean_up:\n    uninstall_priv_desc(&trans_buf);',
                  'clean_up:\n    uninstall_priv_desc(&trans_buf, false);')
    source = once(source, '    uninstall_priv_desc(&trans_buf);',
                  '    uninstall_priv_desc(&trans_buf, true);')
    source = once(source, 'uninstall_priv_desc(&priv_polling_trans);',
                  'uninstall_priv_desc(&priv_polling_trans, false);')
    source = once(source, 'uninstall_priv_desc(&host->cur_trans_buf);',
                  'uninstall_priv_desc(&host->cur_trans_buf, true);')
    return source


def patch_source_62(source):
    if len(re.findall(r'\buninstall_priv_desc\s*\(', source)) != 6:
        raise ValueError('unexpected IDF 6.2 uninstall_priv_desc definition/call count')
    signature = 'static SPI_MASTER_ISR_ATTR void uninstall_priv_desc(spi_trans_priv_t* trans_buf'
    source = once(source, signature + ')\n{', signature + ', bool copy_rx)\n{')
    source = once(source,
        '        memcpy(orig_rx_buffer, trans_buf->buffer_to_rcv, (trans_desc->rxlength + 7) / 8);',
        '        if (copy_rx) {\n'
        '            memcpy(orig_rx_buffer, trans_buf->buffer_to_rcv, (trans_desc->rxlength + 7) / 8);\n'
        '        }')
    source = once(source, 'uninstall_priv_desc(priv_desc);', 'uninstall_priv_desc(priv_desc, false);')
    source = once(source, 'uninstall_priv_desc(&priv_polling_trans);',
                  'uninstall_priv_desc(&priv_polling_trans, false);')
    source = once(source,
        '    ret = spi_bus_lock_bg_request(handle->dev_lock);\n'
        '    if (ret != ESP_OK) {\n        goto clean_up;\n    }\n    return ESP_OK;\n\n'
        'clean_up:\n    uninstall_priv_desc(&trans_buf);',
        '    // xQueueSend transferred ownership. The pinned bus-lock request always\n'
        '    // returns ESP_OK; fail fast if that invariant breaks rather than hand a\n'
        '    // live queued descriptor back to the caller or free its buffers here.\n'
        '    if (spi_bus_lock_bg_request(handle->dev_lock) != ESP_OK) {\n        abort();\n    }\n'
        '    return ESP_OK;\n\n'
        'clean_up:\n    uninstall_priv_desc(&trans_buf, false);')
    source = once(source,
        '    uninstall_priv_desc(&trans_buf);\n    (*trans_desc) = trans_buf.trans;\n\n'
        '    return (trans_buf.trans->flags & (SPI_TRANS_DMA_RX_FAIL | SPI_TRANS_DMA_TX_FAIL)) ? ESP_ERR_INVALID_STATE : ESP_OK;',
        '    esp_err_t result = (trans_buf.trans->flags & (SPI_TRANS_DMA_RX_FAIL | SPI_TRANS_DMA_TX_FAIL)) ? ESP_ERR_INVALID_STATE : ESP_OK;\n'
        '    uninstall_priv_desc(&trans_buf, result == ESP_OK);\n'
        '    (*trans_desc) = trans_buf.trans;\n\n    return result;')
    source = once(source, '    uninstall_priv_desc(&host->cur_trans_buf);',
        '    uninstall_priv_desc(&host->cur_trans_buf, !(trans_flags & (SPI_TRANS_DMA_RX_FAIL | SPI_TRANS_DMA_TX_FAIL)));')
    source = once(source,
        '    ESP_RETURN_ON_FALSE_ISR((ret == ESP_OK) || (ret == ESP_ERR_NOT_SUPPORTED),, SPI_TAG, "sync sct conf buffer failed");',
        '    if (ret != ESP_OK && ret != ESP_ERR_NOT_SUPPORTED) {\n'
        '        // No transfer completion can be synthesized here. Do not start DMA\n'
        '        // or publish a result backed by unsynchronized SCT descriptors.\n'
        '        ESP_DRAM_LOGE(SPI_TAG, "sync sct conf buffer failed");\n'
        '        abort();\n'
        '    }')
    # No ret_queue exists in this mode. Finish DMA bounce ownership before
    # post_cb, after which the caller can reuse the transaction descriptor.
    source = once(source, '// This is run in interrupt context.\nstatic void SPI_MASTER_ISR_ATTR spi_intr',
                  'static void uninstall_priv_desc(spi_trans_priv_t* trans_buf, bool copy_rx);\n\n'
                  '// This is run in interrupt context.\nstatic void SPI_MASTER_ISR_ATTR spi_intr')
    source = once(source, '            spi_post_trans(host);\n            if (!(host->device[cs]->cfg.flags & SPI_DEVICE_NO_RETURN_RESULT)) {',
        '            bool return_result = !(host->device[cs]->cfg.flags & SPI_DEVICE_NO_RETURN_RESULT);\n'
        '            if (!return_result && bus_attr->dma_enabled) {\n'
        '                bool success = !(host->cur_trans_buf.trans->flags & (SPI_TRANS_DMA_RX_FAIL | SPI_TRANS_DMA_TX_FAIL));\n'
        '                uninstall_priv_desc(&host->cur_trans_buf, success);\n'
        '            }\n'
        '            spi_post_trans(host);\n            if (return_result) {')
    return source


def generate(idf, output):
    idf, output = Path(idf).resolve(strict=True), Path(output).resolve()
    # Resolve existing symlinks/junctions before checking. SDK is strictly read-only.
    if output == idf or idf in output.parents:
        raise ValueError('output must not be inside the SDK')
    destination = (output / 'spi_master.c').resolve()
    if destination.parent != output or destination == idf or idf in destination.parents:
        raise ValueError('unsafe output file path')
    original = idf / SOURCE_REL
    if destination.exists() and (os.path.samefile(destination, original) or destination.stat().st_nlink != 1):
        raise ValueError('unsafe output hardlink')
    raw = original.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != IDF62_SOURCE_SHA256 and digest not in RX_COPY_GUARDS:
        raise ValueError('unverified spi_master.c SHA256')
    source = raw.decode('utf-8').replace('\r\n', '\n')
    if digest == IDF62_SOURCE_SHA256:
        patched = patch_source_62(source)
    else:
        patched = patch_source(source, RX_COPY_GUARDS[digest])
    output.mkdir(parents=True, exist_ok=True)
    data = patched.encode('utf-8')
    if not destination.exists() or destination.read_bytes() != data:
        destination.write_bytes(data)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--idf', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        generate(args.idf, args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
