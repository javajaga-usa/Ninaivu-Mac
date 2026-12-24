/**
 * The slideshow on a television (server/tv_page.py): the TV album's
 * photographs in a shuffled order, each once before any comes again.
 *
 * Written for the browsers TVs have, which can be years behind: no modules,
 * no arrow functions, nothing newer than ES5.
 */
(function () {
  'use strict';

  var SHOW_FOR = 15000;            // one photograph
  var ASK_AGAIN = 10 * 60 * 1000;  // for what was added to or left the album
  var RETRY = 20000;               // after the connection or the album is gone
  var HINT_FOR = 10000;
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
    'August', 'September', 'October', 'November', 'December'];

  function byId(id) { return document.getElementById(id); }

  var layers = [byId('one'), byId('two')];
  var front = 0;
  var photos = [];                 // [number, day taken], in the order shown
  var at = -1;
  var asked = 0;
  var paused = false;
  var timer = null;
  var turn = 0;                    // which showing a late picture belongs to
  var missed = 0;

  function say(text) { byId('message').textContent = text; }

  function shuffled(list) {
    var out = list.slice();
    for (var i = out.length - 1; i > 0; i -= 1) {
      var j = Math.floor(Math.random() * (i + 1));
      var kept = out[i];
      out[i] = out[j];
      out[j] = kept;
    }
    return out;
  }

  /** What is still in the album, in the order it was being shown, then the new. */
  function merged(found) {
    var still = {};
    var known = {};
    var seen = 0;
    found.forEach(function (photo) { still[photo[0]] = true; });
    var kept = photos.filter(function (photo, index) {
      known[photo[0]] = true;
      if (still[photo[0]] && index <= at) seen += 1;
      return still[photo[0]];
    });
    at = seen - 1;
    return kept.concat(shuffled(found.filter(function (photo) { return !known[photo[0]]; })));
  }

  function ask(then) {
    var request = new XMLHttpRequest();
    request.open('GET', '/tv/album.json');
    request.timeout = 15000;
    request.onload = function () {
      var found = null;
      try { found = request.status === 200 ? JSON.parse(request.responseText) : null; } catch (e) { found = null; }
      if (!found) { then('Ninaivu could not be reached. Trying again…'); return; }
      asked = Date.now();
      photos = merged(found.photos);
      then(photos.length ? '' : 'No photos to show yet. On the Mac, open the Ninaivu console and choose an album under System, Server, TV album.');
    };
    request.onerror = request.ontimeout = function () {
      then('Ninaivu could not be reached. Trying again…');
    };
    request.send();
  }

  function later(wait) {
    clearTimeout(timer);
    timer = paused ? null : setTimeout(function () { step(1); }, wait);
  }

  function dayOf(key) {
    var parts = /^(\d{4})-(\d\d)-(\d\d)/.exec(key);
    if (!parts || !MONTHS[parts[2] - 1]) return '';
    return Number(parts[3]) + ' ' + MONTHS[parts[2] - 1] + ' ' + parts[1];
  }

  function blank(text) {
    layers[0].className = layers[1].className = 'photo';
    byId('when').textContent = '';
    say(text);
  }

  function step(by) {
    clearTimeout(timer);
    var mine = turn += 1;
    if (!photos.length || Date.now() - asked > ASK_AGAIN) {
      ask(function (problem) {
        if (mine !== turn) return;
        // With the connection gone, the photograph on the screen stays.
        if (!photos.length) { blank(problem); later(RETRY); return; }
        if (problem) { asked = Date.now() - ASK_AGAIN + RETRY; }
        show(by, mine);
      });
      return;
    }
    show(by, mine);
  }

  function show(by, mine) {
    at += by;
    if (at >= photos.length) {
      var last = photos[photos.length - 1];
      photos = shuffled(photos);
      if (photos.length > 1 && photos[0] === last) photos.push(photos.shift());
      at = 0;
    }
    if (at < 0) at = photos.length - 1;
    var photo = photos[at];
    var address = '/tv/photo/' + photo[0] + '.jpg';
    var ready = new Image();
    ready.onload = function () {
      if (mine !== turn) return;
      missed = 0;
      var next = layers[1 - front];
      next.onload = function () {
        next.onload = null;
        if (mine !== turn) return;
        layers[front].className = 'photo';
        next.className = 'photo shown';
        front = 1 - front;
        say('');
        byId('when').textContent = dayOf(photo[1]);
        later(SHOW_FOR);
      };
      next.src = address;
    };
    ready.onerror = function () {
      if (mine !== turn) return;
      missed += 1;
      // One photograph that cannot be read is passed over; several in a row
      // are Ninaivu or the network being away.
      if (missed < 3) { step(by); return; }
      missed = 0;
      asked = 0;
      later(RETRY);
    };
    ready.src = address;
  }

  function fullScreen() {
    var page = document.documentElement;
    if (document.fullscreenElement || document.webkitFullscreenElement) return false;
    var go = page.requestFullscreen || page.webkitRequestFullscreen;
    if (!go) return false;
    var going = go.call(page);
    if (going && going.catch) going.catch(function () {});
    return true;
  }

  function hint(text) {
    byId('hint').textContent = text;
    byId('hint').className = '';
    clearTimeout(hint.timer);
    hint.timer = setTimeout(function () { byId('hint').className = 'gone'; }, HINT_FOR);
  }

  /** OK: full screen the first time, then pause and carry on. */
  function ok() {
    stayAwake();
    if (fullScreen()) { byId('hint').className = 'gone'; return; }
    paused = !paused;
    if (paused) { clearTimeout(timer); hint('Paused. Press OK to carry on.'); } else { byId('hint').className = 'gone'; step(1); }
  }

  function stayAwake() {
    var playing = byId('awake').play();
    if (playing && playing.catch) playing.catch(function () {});
  }

  function tick() {
    var now = new Date();
    var minutes = now.getMinutes();
    byId('clock').textContent = (now.getHours() % 12 || 12) + ':' + (minutes < 10 ? '0' : '') + minutes;
  }

  document.addEventListener('keydown', function (event) {
    var key = event.keyCode;
    if (key === 13 || key === 32 || key === 23 || key === 179) { event.preventDefault(); if (!event.repeat) ok(); }
    else if (key === 39 || key === 22) { event.preventDefault(); step(1); }
    else if (key === 37 || key === 21) { event.preventDefault(); step(-1); }
  });
  document.addEventListener('click', ok);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) stayAwake(); });

  tick();
  setInterval(tick, 5000);
  hint(byId('hint').textContent);
  stayAwake();
  step(1);
}());
