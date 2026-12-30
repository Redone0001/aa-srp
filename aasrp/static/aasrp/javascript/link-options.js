document.addEventListener('DOMContentLoaded', () => {
    'use strict';

    const field = document.querySelector('.aa-srp .aasrp-audience');

    if (!field) {
        return;
    }

    const search = field.querySelector('input[type="search"]');
    const summary = field.querySelector('summary span');
    const reopen = field.querySelector('[name="reopen_to_all"]');
    const choices = Array.from(field.querySelectorAll('.aasrp-group-options label'));

    const refresh = () => {
        const query = search.value.toLocaleLowerCase().trim();
        const selected = choices.filter((label) => label.querySelector('input').checked);

        choices.forEach((label) => {
            label.hidden = !label.textContent.toLocaleLowerCase().includes(query);
        });
        field.querySelector('[data-no-groups]').hidden = choices.some((label) => !label.hidden);
        const emptyLabel = reopen && !reopen.checked ? summary.dataset.closedLabel : summary.dataset.publicLabel;
        summary.textContent = selected.length
            ? `${summary.dataset.privateLabel} (${selected.length}) · ${selected.map((label) => label.textContent.trim()).join(', ')}`
            : emptyLabel;
    };

    search.addEventListener('input', refresh);
    field.addEventListener('change', refresh);
    refresh();
});
