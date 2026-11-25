'use strict';
document.querySelectorAll('time[data-utc]').forEach(function (element) {
    if (!element.dataset.utc) return;
    const date = new Date(element.dataset.utc);
    if (!Number.isNaN(date.getTime())) {
        element.textContent = date.toLocaleString('vi-VN', {timeZone: 'Asia/Ho_Chi_Minh'});
    }
});
setInterval(function () {
    if (!document.hidden) window.location.reload();
}, 30000);
