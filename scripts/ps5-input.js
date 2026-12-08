/* Loaded before the app. The frontend adapter owns activation and focus.
 * Do not infer physical buttons from undocumented browser keycodes. */
(function () {
  'use strict';
  window.__NUVIO_PS5__ = true;
  // Moving/scrolling cards beneath a pointer must never trigger hover focus steals.
  ['mouseover', 'mouseenter', 'mousemove', 'mouseout', 'mouseleave',
   'pointerover', 'pointerenter', 'pointermove', 'pointerout', 'pointerleave'].forEach(function (type) {
    document.addEventListener(type, function (event) {
      event.preventDefault?.();
      event.stopImmediatePropagation();
    }, true);
  });
  ['pointerdown', 'mousedown'].forEach(function (type) {
    document.addEventListener(type, function (event) {
      if (window.__nuvioPs5PointerDown) window.__nuvioPs5PointerDown(event);
    }, true);
  });
  document.addEventListener('click', function (event) {
    if (window.__nuvioPs5Activate) window.__nuvioPs5Activate(event);
  }, true);
  window.addEventListener('keydown', function (event) {
    if (!event.isTrusted || event.repeat || !window.__nuvioNoteInput) return;
    var key = event.key;
    var code = Number(event.keyCode || 0);
    // F1-F8 are observed PS5 DualSense browser events (Triangle/Square/Options/L1/R1/L2/R2).
    if ((code >= 112 && code <= 119) || /^F[1-8]$/.test(String(key || ''))) {
      window.__nuvioNoteInput('controller', performance.now());
      return;
    }
    // Arrows, Enter, Escape and Backspace are shared with the DualSense controller
    // in the PS5 system browser; switch to remote hints only on remote-specific keys.
    var remoteKey = typeof key === 'string' && (
      key.indexOf('Media') === 0 || key.indexOf('Audio') === 0 ||
      key.indexOf('ColorF') === 0 || key.indexOf('Channel') === 0 ||
      key === 'ContextMenu' || key === 'Guide' || key === 'Subtitle' || key === 'Info'
    );
    if (remoteKey) window.__nuvioNoteInput('remote', performance.now());
  }, true);
  var padButtons = [];
  function pollGamepads() {
    var pads = navigator.getGamepads ? navigator.getGamepads() : null;
    if (pads && window.__nuvioNoteInput) {
      for (var i = 0; i < pads.length; i++) {
        var pad = pads[i];
        if (!pad || !pad.buttons) continue;
        var mask = 0;
        for (var b = 0; b < pad.buttons.length && b < 24; b++) {
          if (pad.buttons[b] && pad.buttons[b].pressed) mask |= 1 << b;
        }
        var previous = padButtons[i] || 0;
        if ((mask & ~previous) !== 0) window.__nuvioNoteInput('controller', performance.now());
        padButtons[i] = mask;
      }
    }
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(pollGamepads);
  }
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(pollGamepads);
}());
