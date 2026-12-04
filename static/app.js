'use strict';

$(function () {
  var TOKEN_KEY = 'automation_v1_jwt';
  var mode = 'login';

  function token() { return window.localStorage.getItem(TOKEN_KEY) || ''; }
  function saveToken(t) { t ? window.localStorage.setItem(TOKEN_KEY, t) : window.localStorage.removeItem(TOKEN_KEY); }

  function req(url, opts) {
    var o = opts || {};
    var headers = { 'Content-Type': 'application/json' };
    if (token()) headers.Authorization = 'Bearer ' + token();
    return window.fetch(url, {
      method: o.method || 'GET',
      headers: headers,
      body: o.body ? JSON.stringify(o.body) : undefined,
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.detail || 'Error ' + r.status);
        return d;
      });
    });
  }

  function refreshJobs() {
    req('/api/jobs').then(function (d) {
      var $ul = $('#jobs-list').empty();
      (d.jobs || []).forEach(function (j) {
        var $li = $('<li>').addClass('job-item');
        $li.append($('<strong>').text(j.status + ' • ' + j.topic));
        $li.append($('<small>').text('Mode: ' + j.mode + ' • Words: ' + j.word_count));
        var $del = $('<button>').addClass('btn btn-ghost').attr('type', 'button').text('Delete');
        $del.on('click', function () {
          req('/api/jobs/' + encodeURIComponent(j.id), { method: 'DELETE' }).then(refreshJobs);
        });
        $li.append($del);
        $ul.append($li);
      });
    }).catch(function () {
      saveToken('');
      $('#console, #signout-btn').addClass('hidden');
      $('#auth-card').removeClass('hidden');
    });
  }

  function openConsole() {
    $('#auth-card').addClass('hidden');
    $('#console, #signout-btn').removeClass('hidden');
    refreshJobs();
  }

  req('/readyz').then(function (d) {
    $('#status-badge').text('Ready • ' + (d.ai_mode || 'planner'));
  });

  $('#tab-login').on('click', function () { mode = 'login'; $('#tab-login').addClass('active'); $('#tab-register').removeClass('active'); $('#full-name').addClass('hidden'); $('#auth-btn').text('Sign In'); });
  $('#tab-register').on('click', function () { mode = 'register'; $('#tab-register').addClass('active'); $('#tab-login').removeClass('active'); $('#full-name').removeClass('hidden'); $('#auth-btn').text('Create Operator'); });

  $('#auth-form').on('submit', function (e) {
    e.preventDefault();
    $('#auth-err').addClass('hidden').text('');
    var body = { email: $('#email').val(), password: $('#password').val() };
    if (mode === 'register') body.full_name = $('#full-name').val();
    req(mode === 'register' ? '/api/auth/register' : '/api/auth/login', { method: 'POST', body: body })
      .then(function (d) { saveToken(d.token); openConsole(); })
      .catch(function (err) { $('#auth-err').removeClass('hidden').text(err.message); });
  });

  $('#job-form').on('submit', function (e) {
    e.preventDefault();
    req('/api/jobs', {
      method: 'POST',
      body: {
        topic: $('#job-topic').val(),
        mode: $('#job-mode').val(),
        niche: $('#job-niche').val(),
        target_duration_sec: Number($('#job-dur').val()),
      },
    }).then(function (d) {
      $('#job-output').removeClass('hidden').text(JSON.stringify(d.job, null, 2));
      refreshJobs();
    });
  });

  $('#signout-btn').on('click', function () { saveToken(''); $('#console, #signout-btn').addClass('hidden'); $('#auth-card').removeClass('hidden'); });

  if (token()) openConsole();
});
