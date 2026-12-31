/* global _copyToClipboard, aaSrpSettings */

$(document).ready(() => {
    'use strict';

    const modalSrpRequestDetails = $('#srp-request-details');
    /**
     * Modal: SRP request details
     */
    // Keep an earlier response from replacing the next pilot's details or quote.
    let detailsRequest;
    let detailsUrl;
    const loadDetails = async (fit = '', action = '', signature = '') => {
        detailsRequest?.abort();
        detailsRequest = new AbortController();
        const body = modalSrpRequestDetails.find('.modal-body');
        const url = new URL(detailsUrl, window.location.origin);

        if (fit) {
            url.searchParams.set('fit', fit);
        }

        body.attr('aria-busy', 'true').html('<div class="spinner-border" role="status"></div>');

        try {
            const response = await fetch(url, {
                method: action ? 'POST' : 'GET',
                body: action ? new URLSearchParams({action, signature}) : undefined,
                headers: {'X-CSRFToken': aaSrpSettings.csrfToken},
                signal: detailsRequest.signal,
                mode: 'same-origin',
                redirect: 'error'
            });

            if (!response.ok) {
                throw new Error(response.statusText);
            }

            body.html(await response.text()).removeAttr('aria-busy');

            if (action) {
                modalSrpRequestDetails.trigger('aasrp:updated');
            }

            if (fit) {
                body.find('#aasrp-compare-fit').trigger('focus');
            }
        } catch (error) {
            if (error.name !== 'AbortError') {
                body.text(modalSrpRequestDetails.data('failure')).removeAttr('aria-busy');
            }
        }
    };

    modalSrpRequestDetails
        .on('show.bs.modal', (event) => {
            detailsUrl = $(event.relatedTarget).data('link');
            loadDetails();
        })
        .on('change', '#aasrp-compare-fit', (event) => loadDetails(event.target.value))
        .on('click', '[data-load-equipment]', () => loadDetails('', 'load'))
        .on('click', '[data-confirm-fit]', (event) => {
            const {confirmFit, signature} = event.currentTarget.dataset;

            loadDetails(confirmFit, 'confirm', signature);
        })
        .on('click', '[data-reset-fit]', () => loadDetails('', 'reset'))
        .on('click', '.aasrp-copy', async (event) => {
            const button = event.currentTarget;
            const copied = await _copyToClipboard(button.dataset.amount);

            button.closest('.aasrp-quote').querySelector('[data-copy-status]').textContent = copied
                ? button.dataset.success
                : button.dataset.failure;
        })
        .on('hide.bs.modal', () => {
            detailsRequest?.abort();
            modalSrpRequestDetails.find('.modal-body').empty();
        });
});
