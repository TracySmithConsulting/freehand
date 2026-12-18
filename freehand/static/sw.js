// FreeHand's service worker (docs/other-devices.md). It has one job: when
// this device can't get through to FreeHand (the computer it runs on is
// off or asleep, or this device is on another network), show FreeHand's
// own page saying so, in plain words, instead of the browser's error.
//
// It keeps nothing private: only that page and an icon. It never touches
// what FreeHand sends or receives (/api/...), and FreeHand's page itself
// always comes fresh from FreeHand, never from a copy kept here.
'use strict';

var CACHE = 'freehand-offline-v1';
var OFFLINE = '/static/offline.html';
var KEEP = [OFFLINE, '/static/icons/icon-192.png'];

self.addEventListener('install', function(event) {
  event.waitUntil(
    caches.open(CACHE)
      .then(function(cache) { return cache.addAll(KEEP); })
      .then(function() { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function(event) {
  event.waitUntil(
    caches.keys().then(function(names) {
      return Promise.all(names.map(function(name) {
        return name.indexOf('freehand-offline-') === 0 && name !== CACHE ? caches.delete(name) : null;
      }));
    }).then(function() { return self.clients.claim(); })
  );
});

// A password at the front door (a hosted FreeHand): the browser asks for it
// in its own box, which a service worker's requests can never show. The
// page doesn't switch this worker on there. If a front door appears later,
// step aside for good and load again, so the browser can ask.
function stepAside() {
  return self.registration.unregister().then(function() {
    return new Response(
      '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta http-equiv="refresh" content="0">' +
      '<title>FreeHand</title></head><body><p>Opening FreeHand...</p></body></html>',
      { headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } }
    );
  });
}

self.addEventListener('fetch', function(event) {
  if (event.request.mode !== 'navigate') return;  // only opening a page
  event.respondWith(
    fetch(event.request).then(function(response) {
      if (response.status === 401 && response.headers.has('WWW-Authenticate')) return stepAside();
      return response;
    }).catch(function() {
      return caches.match(OFFLINE).then(function(page) { return page || Response.error(); });
    })
  );
});
