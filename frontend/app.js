(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const phaseLabels = {
    positions: 'Раунд 1. Позиции',
    negotiation: 'Раунд 2. Переговоры',
    amendments: 'Раунд 3. Поправки',
    preparing_protocol: 'Подготовка протокола',
    forecasting: 'Расчёт прогноза',
    voting: 'Голосование',
    calculating_result: 'Расчёт последствий',
  };
  const voteLabels = { for: 'За', against: 'Против', abstain: 'Воздержался' };
  const fundingLabels = {
    max_money: 'Потолок взноса в смету',
  };
  const roleDisplayOrder = [
    'city_administration',
    'industrial_holding',
    'regional_government',
    'city_residents',
    'environmental_ngo',
  ];
  const roleDefaultNames = {
    city_administration: 'Администрация',
    industrial_holding: 'Промкомплекс',
    regional_government: 'Регион',
    city_residents: 'Жители',
    environmental_ngo: 'Эко-НКО',
  };
  const selectedScenarioKey = 'city_n_selected_scenario';
  const formatNumber = new Intl.NumberFormat('ru-RU');
  const savedGame = 'city_n_game_id';
  const draftKey = (id) => `city_n_draft_${id}`;
  const analysisKey = (id) => `city_n_analysis_v2_${id}`;
  const analysisRoleKey = (id) => `city_n_analysis_role_${id}`;
  const analysisRetryDelays = [0, 800, 2000];
  const createKey = 'city_n_create_key';
  const readableValue = (value) => (typeof value === 'number' ? formatNumber.format(value) : value);
  const guiltLabels = new Map([
    ['shared', 'Город и холдинг'],
    ['holding', 'Холдинг'],
    ['city', 'Город'],
  ]);
  const technologyLabels = new Map([
    ['basic', 'Базовый ремонт'],
    ['ndt', 'НДТ'],
  ]);
  const outcomeIdByTitle = new Map([
    ['Открытая река', 'open_river'],
    ['Чистая вода, закрытые данные', 'closed_data'],
    ['Компромисс', 'compromise'],
    ['Экология ценой застоя', 'industrial_slump'],
    ['Решили без жителей', 'without_residents'],
    ['Сорванный план', 'pdk_failure'],
    ['Повторная авария', 'second_accident'],
    ['Долгострой', 'dolgostroy'],
    ['Недострой', 'nedostroy'],
    ['Каждый сам за себя', 'each_for_self'],
    ['Застой', 'stagnation'],
  ]);
  const realCityCases = {
    open_river: [
      {
        city: 'Отрадный, Самарская область',
        summary: 'В рамках проекта «Оздоровление Волги» при федеральном и региональном софинансировании (>924 млн ₽) модернизировали очистные мощностью 13 тыс. м³/сут с полной биологической очисткой и УФ-обеззараживанием — объект прошёл проверки и вышел на целевые показатели.',
      },
      {
        city: 'Москва (Курьяновские и Люберецкие ОС)',
        summary: 'Масштабная реконструкция блоков очистки включила автоматические датчики качества воды в реальном времени и передачу данных в диспетчерские центры в сочетании с публичной отчётностью по снижению сбросов и запахов.',
      },
    ],
    closed_data: [
      {
        city: 'Нижнекамск, Татарстан',
        summary: 'Крупные предприятия промузла внедряют автоматические датчики контроля по закону об охране окружающей среды, однако сырые показатели передаются преимущественно в ведомственный контур Росприроднадзора, из-за чего у жителей сохраняется запрос на открытый доступ и свои замеры.',
      },
      {
        city: 'Липецк',
        summary: 'При модернизации производств и ведомственном контроле отсутствие простого «прямого эфира» с показаниями источников подталкивает местные НКО требовать открытых витрин данных и вести параллельный общественный мониторинг.',
      },
    ],
    compromise: [
      {
        city: 'Череповец, Вологодская область',
        summary: 'Город и крупнейшие предприятия поэтапно договорились о программах модернизации и постах мониторинга на границах санитарно-защитных зон — ценой взаимных уступок по срокам и объёму открываемых для жителей данных.',
      },
      {
        city: 'Ревда, Свердловская область (запуск 2025 года)',
        summary: 'После многолетних судов и перераспределения обязательств между муниципальным, областным водоканалами и подрядчиками новые очистные на 20 тыс. м³/сут удалось довести до тестового пуска через серию хозяйственных компромиссов.',
      },
    ],
    industrial_slump: [
      {
        city: 'Байкальск, Иркутская область',
        summary: 'Экологические ограничения и закрытие градообразующего БЦБК резко улучшили перспективы очистки озера, но обернулись сокращением рабочих мест, спадом доходов и длительным оттоком трудоспособного населения из моногорода.',
      },
      {
        city: 'Карабаш и моногорода Урала',
        summary: 'В периоды жёсткого снижения загрузки металлургических мощностей ради снижения выбросов города сталкиваются с падением зарплат смежников и обострением дилеммы между чистым воздухом и занятостью.',
      },
    ],
    pdk_failure: [
      {
        city: 'Магнитогорск и промышленные центры Южного Урала',
        summary: 'При несоблюдении промежуточных этапов снижения выбросов надзорные органы отзывают послабления и начисляют оборотные штрафы, возвращая конфликт между предприятиями и общественностью в судебную плоскость.',
      },
      {
        city: 'Норильск и проекты «Чистого воздуха»',
        summary: 'Сдвиг промежуточных контрольных точек модернизации при сохранении высокой загрузки старых цехов усиливает претензии Росприроднадзора и прокуратуры, сводя на нет эффект формальных экологических соглашений.',
      },
    ],
    second_accident: [
      {
        city: 'Норильск (разлив 2020 года)',
        summary: 'Повторное разрушение промышленной инфраструктуры на фоне износа и недостаточного контроля привело к масштабному вторичному загрязнению водоёмов, многомиллиардным штрафам и жёсткому пересмотру надзорных требований.',
      },
      {
        city: 'Промышленные сбросы в бассейне Волги и Камы',
        summary: 'Даже после локальных ремонтов очистных сооружений отсутствие комплексной модернизации и независимого круглосуточного мониторинга оборачивалось залповыми повторными сбросами и новой волной жалоб жителей.',
      },
    ],
    without_residents: [
      {
        city: 'Копейск, Челябинская область',
        summary: 'Предложенный проект реконструкции очистных вызвал протесты горожан и активистов «Народного фронта»: он предусматривал очистку лишь от 6 из 12 видов загрязнений и ставил под угрозу озеро Курлады. Конфликт перешёл в обращения к прокуратуре с требованием пересмотра проекта.',
      },
      {
        city: 'Региональные публичные слушания по сбросам',
        summary: 'В ряде промышленных городов утверждение схем водоотведения без реального согласования с жителями и эко-НКО приводит к политизации темы, жалобам в надзорные органы и многолетнему противостоянию.',
      },
    ],
    dolgostroy: [
      {
        city: 'Ревда, Свердловская область (бассейн р. Чусовой)',
        summary: 'Планы по обновлению изношенных на 70–100% очистных тянулись с 2009 года до тестового запуска осенью 2025-го, сопровождаясь сменой подрядчиков, судебными исками между водоканалами и усталостью горожан от затянувшегося ожидания.',
      },
      {
        city: 'Города Черноморского побережья (Геленджик, Сочи)',
        summary: 'Срывы и переносы сроков модернизации коллекторов и очистных в пиковые сезоны неоднократно оборачивались авариями, графиками подачи и экстренным подвозом воды автоцистернами, вызывая волну жалоб жителей.',
      },
    ],
    nedostroy: [
      {
        city: 'Волгоград (остров Голодный)',
        summary: 'Реконструкция ключевых сооружений биологической очистки столкнулась со срывами сроков подрядчиками, технологическими недоделками и проверками контролирующих ведомств, надолго задержав полноценный ввод узла.',
      },
      {
        city: 'Объекты Поволжья в нацпроекте «Экология»',
        summary: 'Проверки Счётной палаты и Госдумы фиксировали случаи, когда средства на очистные распределялись и частично осваивались, но из-за ошибок проектирования и нехватки пусконаладки станции годами не выходили на нормативную очистку.',
      },
    ],
    each_for_self: [
      {
        city: 'Липецк и Нижнекамск (гражданский мониторинг)',
        summary: 'Когда общего соглашения о прозрачности нет, эко-активисты и НКО самостоятельно разворачивают сети народного мониторинга и независимые замеры, а город и заводы точечно закрывают отдельные локальные проблемы.',
      },
      {
        city: 'Муниципалитеты с аварийным подвозом воды',
        summary: 'При замороженной общей реконструкции местные власти вынуждены самостоятельно организовывать подвоз питьевой воды автоцистернами в отдельные районы, пока спор о финансировании стройки остаётся без решения.',
      },
    ],
    stagnation: [
      {
        city: 'Проблемные узлы Нижегородской и Самарской областей',
        summary: 'При затянутых спорах, ошибках в проектах и отсутствии единого контроля обновление ряда очистных фактически встало на паузу, а неочищенные или полуочищенные стоки продолжили поступать в водоёмы при нарастающем недовольстве населения.',
      },
      {
        city: 'Копейск (узел у озера Курлады)',
        summary: 'Противостояние вокруг несогласованного проекта реконструкции привело к остановке прежних решений и длительному разбирательству сторон без реального запуска обновлённых сооружений.',
      },
    ],
  };

  function conditionValue(id, value) {
    if (id === 'guilt' && guiltLabels.has(value)) return guiltLabels.get(value);
    if (id === 'technology' && technologyLabels.has(value)) return technologyLabels.get(value);
    return typeof value === 'boolean' ? (value ? 'Да' : 'Нет') : readableValue(value);
  }

  function publicText(text) {
    const votes = { for: 'голос «за»', against: 'голос «против»', abstain: 'воздержание', none: 'без голосования' };
    return text
      .replace(/[ \t]*\(\s*vote\s*[:=]\s*["'«]?(?:for|against|abstain|none)\b["'»]?\s*\)/gi, '')
      .replace(/\bvote\s*[:=]\s*["'«]?(for|against|abstain|none)\b["'»]?/gi,
        (_code, vote) => votes[vote.toLowerCase()])
      .replace(/(?:\bguilt\s*[:=]\s*)?["'«]?\bshared\b["'»]?/gi, 'обоюдная вина города и холдинга');
  }

  function mergeAnalysis(previous, report) {
    if (!report.message_ids) return report;
    const byMessage = new Map();
    for (const finding of [...(previous?.findings || []), ...report.findings]) {
      byMessage.set(finding.references[0].message_id, finding);
    }
    const summary = report.findings.length ? report : previous || report;
    return {
      ...report,
      paragraph: summary.paragraph,
      observation: summary.observation,
      references: summary.references,
      findings: report.message_ids.flatMap((id) => (byMessage.has(id) ? [byMessage.get(id)] : [])),
      missing_message_ids: report.message_ids.filter((id) => !byMessage.has(id)),
      strategy_excerpt: report.strategy_excerpt ?? previous?.strategy_excerpt,
      suggested_strategy: report.suggested_strategy ?? previous?.suggested_strategy,
    };
  }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function validQuestionValue(question, value) {
    const bounds = question.number_range;
    return bounds
      ? Number.isInteger(value) && value >= bounds.minimum && value <= bounds.maximum
      : question.options.some((option) => Object.is(option.value, value));
  }

  function requestKey() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (part) => part.toString(16).padStart(2, '0')).join('');
  }

  async function api(path = '', method = 'GET', body, key, extraHeaders) {
    const headers = { ...extraHeaders };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (method === 'POST') headers['Idempotency-Key'] = key || requestKey();
    const url = `/api/v1/games${path}`;
    const options = { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store' };
    let response;
    try {
      response = await fetch(url, options);
    } catch (error) {
      if (method === 'GET') throw error;
      response = await fetch(url, options);
    }
    const payload = await response.json().catch(() => null);
    if (response.ok && payload !== null) return payload;
    throw Object.assign(new Error(payload?.message || 'Запрос не выполнен.'), payload, { status: response.status });
  }

  class GameApp {
    constructor(accountEnabled) {
      this.accountEnabled = accountEnabled;
      this.game = null;
      this.draft = null;
      this.scenariosCatalog = null;
      this.scenariosPromise = null;
      this.selectedScenarioId = null;
      this.cursor = 0;
      this.messages = new Map();
      this.rounds = new Map();
      this.analysisResults = new Map();
      this.analysisFailures = new Set();
      this.questionnaireReviews = new Map();
      this.pollTimer = null;
      this.pollRefresh = false;
      this.busy = false;
      this.speechReveal = null;

      window.addEventListener('hashchange', () => this.route());
      document.querySelector('.skip-link').onclick = (event) => {
        event.preventDefault();
        $('main-info-col').focus();
      };
      $('my-games').hidden = !this.accountEnabled;
      $('my-games').onclick = () => void this.showMyGames();
      $('exit-btn').onclick = () => this.accountEnabled ? void this.logout() : window.close();
      $('role-settings').onsubmit = (event) => {
        event.preventDefault();
        const button = $('submit-settings-btn');
        void this.act(async () => {
          button.setAttribute('aria-busy', 'true');
          button.textContent = 'СОХРАНЯЕМ…';
          try {
            await this.start();
          } finally {
            button.textContent = 'ГОТОВО';
            button.removeAttribute('aria-busy');
          }
        });
      };
      const autoDialog = $('auto-settings-dialog');
      autoDialog.addEventListener('close', () => {
        const targetRole = this.pendingAutoRole || this.selectedRole;
        this.pendingAutoRole = null;
        if (autoDialog.returnValue === 'confirm' && this.currentScreen === 'settings') {
          this.fillDefaults(targetRole);
        }
      });
      $('latest-speech').onclick = () => {
        const item = this.latestSpeech();
        item?.focus({ preventScroll: true });
        this.scrollToSpeech(item);
      };
      $('next-role').onclick = () => {
        const index = this.roles.findIndex((role) => role.id === this.selectedRole);
        if (index < 0 || index + 1 >= this.roles.length) return;
        this.selectRole(this.roles[index + 1].id);
        this.saveDraft();
        $('main-info-col').scrollTop = 0;
        $('questionnaire-title').focus();
      };
      $('pause-btn').onclick = () => this.act(() => this.command(this.game.pause_state === 'none' ? '/pause' : '/continue'));
      $('stop-btn').onclick = () => this.act(() => this.command('/cancel'));
      $('retry-result').onclick = () => this.act(() => this.command('/retry-result'));
      $('analysis-form').onsubmit = (event) => {
        event.preventDefault();
        void this.requestAnalysis();
      };
      $('analysis-role').onchange = () => this.resumeAnalysis();
      $('open-assistant').onclick = () => { window.location.hash = 'assistant'; };
      $('play-scenario-btn').onclick = () => void this.playSelectedScenario();
      $('finish-game').onclick = () => {
        this.clear();
        this.navigate('start');
      };
      this.bindAutoHideScrollbars();
      this.initStartSlideshow();
      void this.loadScenarios().catch(() => {});
      void this.restore();
    }

    async logout() {
      try {
        const response = await fetch('/api/v1/auth/logout', { method: 'POST' });
        if (!response.ok) throw new Error('Выйти из аккаунта не удалось.');
        this.clear();
        sessionStorage.removeItem(createKey);
        window.location.replace('/auth.html');
      } catch {
        this.notice('game-error', 'Выйти из аккаунта не удалось.');
      }
    }

    async showMyGames() {
      const dialog = $('my-games-dialog');
      const list = $('my-games-list');
      const status = $('my-games-notice');
      list.replaceChildren();
      status.textContent = 'Загружаем партии…';
      dialog.showModal();
      try {
        const games = await api();
        status.textContent = games.length ? '' : 'Сохранённых партий пока нет.';
        const date = new Intl.DateTimeFormat('ru', { dateStyle: 'medium', timeStyle: 'short' });
        const labels = {
          draft: 'Черновик', running: 'Идёт', completed: 'Завершена',
          cancelled: 'Отменена', failed: 'Прервана',
        };
        for (const game of games) {
          const row = element('li');
          const label = `${date.format(new Date(game.created_at))} · ${labels[game.status]} · Реплик: ${game.message_count}`;
          const button = element('button', label, 'dialog-btn');
          button.type = 'button';
          button.onclick = async () => {
            try {
              const snapshot = await api(`/${game.game_id}`);
              this.clear(true);
              history.replaceState(null, '', '/');
              this.apply(snapshot, true);
              dialog.close();
            } catch (error) {
              status.textContent = error.message || 'Не удалось открыть партию.';
            }
          };
          row.append(button);
          list.append(row);
        }
      } catch (error) {
        if (error.status === 401) window.location.replace('/auth.html');
        else status.textContent = error.message || 'Не удалось загрузить список партий.';
      }
    }

    initStartSlideshow() {
      const slides = Array.from(document.querySelectorAll('#start-art .start-slide'));
      if (slides.length < 2) return;
      let current = 0;
      const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
      setInterval(() => {
        if (this.currentScreen !== 'start' || document.hidden || reduced.matches) return;
        const next = (current + 1) % slides.length;
        slides[current].classList.remove('active');
        slides[next].classList.add('active');
        current = next;
      }, 3800);
    }

    bindAutoHideScrollbars() {
      const timers = new WeakMap();
      const show = (target, delay = 900) => {
        target.classList.add('is-scrolling');
        clearTimeout(timers.get(target));
        timers.set(target, setTimeout(() => target.classList.remove('is-scrolling'), delay));
      };
      for (const container of [$('main-info-col'), ...document.querySelectorAll('.menu-grid')]) {
        container.addEventListener('scroll', () => show(container), { passive: true });
        container.addEventListener('mousemove', (event) => {
          const rect = container.getBoundingClientRect();
          if (rect.right - event.clientX <= 18 && container.scrollHeight > container.clientHeight) {
            show(container, 1200);
          }
        }, { passive: true });
      }
      window.addEventListener('scroll', () => {
        show(document.documentElement);
        show(document.body);
      }, { passive: true });
    }

    get roles() {
      return this.game.scenario.roles;
    }

    roleName(id) {
      return this.roles.find((role) => role.id === id)?.name || id;
    }

    notice(id, message = '') {
      const node = $(id);
      if (node.textContent !== message) node.textContent = message;
      node.hidden = !message;
      if (id === 'setup-mode') {
        const card = $('setup-card');
        if (card) card.hidden = $('setup-mode').hidden;
      }
    }

    async act(callback) {
      if (this.busy) return;
      this.busy = true;
      this.lockSettings(true);
      this.notice('game-error');
      try {
        await callback();
      } catch (error) {
        this.handleError(error);
      } finally {
        this.busy = false;
        this.lockSettings(false);
      }
    }

    lockSettings(locked) {
      for (const id of ['submit-settings-btn', 'next-role']) $(id).disabled = locked;
      for (const btn of $('roles-nav').querySelectorAll('.role-auto-btn')) btn.disabled = locked;
      $('roles-nav').inert = locked;
      $('role-settings').inert = locked;
    }

    handleError(error) {
      if (error.status === 401 && this.accountEnabled) {
        this.clear();
        window.location.replace('/auth.html');
      } else if (error.status === 404 && error.code !== 'ROLE_NOT_FOUND') {
        this.clear();
        this.navigate(window.location.hash === '#instruction' ? 'instruction' : 'start');
        this.notice('game-error', 'Партия недоступна. Начните новую игру.');
      } else {
        this.notice('game-error', error.message || 'Не удалось связаться с сервером.');
      }
    }

    async loadScenarios() {
      if (this.scenariosCatalog) return this.scenariosCatalog;
      if (!this.scenariosPromise) {
        this.scenariosPromise = fetch('/api/v1/scenarios', { cache: 'no-store' })
          .then(async (response) => {
            const payload = await response.json().catch(() => null);
            if (!response.ok || !payload?.scenarios?.length) {
              throw new Error(payload?.message || 'Не удалось загрузить список сценариев.');
            }
            this.scenariosCatalog = payload;
            return payload;
          })
          .finally(() => {
            this.scenariosPromise = null;
          });
      }
      return this.scenariosPromise;
    }

    scenarioCard(scenarioId) {
      return this.scenariosCatalog?.scenarios?.find((item) => item.id === scenarioId) || null;
    }

    preferredScenarioId() {
      const ids = new Set((this.scenariosCatalog?.scenarios || []).map((item) => item.id));
      const stored = localStorage.getItem(selectedScenarioKey);
      if (stored && (!ids.size || ids.has(stored))) return stored;
      const fromGame = this.draft?.scenarioId || this.game?.settings?.scenario_id || this.game?.scenario?.scenario_id;
      if (fromGame && (!ids.size || ids.has(fromGame))) return fromGame;
      return this.scenariosCatalog?.default_scenario || 'boiling_point';
    }

    async openScenariosScreen() {
      this.screen('scenarios');
      this.notice('scenario-load-error');
      try {
        await this.loadScenarios();
        if (!this.selectedScenarioId || !this.scenarioCard(this.selectedScenarioId)) {
          this.selectedScenarioId = this.preferredScenarioId();
        }
        this.renderScenarios();
      } catch (error) {
        this.notice('scenario-load-error', error.message || 'Не удалось загрузить сценарии.');
      }
    }

    selectScenario(scenarioId) {
      if (!this.scenarioCard(scenarioId)) return;
      this.selectedScenarioId = scenarioId;
      localStorage.setItem(selectedScenarioKey, scenarioId);
      if (this.game?.status === 'draft' && this.draft) {
        this.draft.scenarioId = scenarioId;
        this.syncSettingsToScenario();
        this.saveDraft();
        if (this.selectedRole) this.selectRole(this.selectedRole);
      }
      this.renderScenarios();
      $('main-info-col').scrollTop = 0;
    }

    renderScenarios() {
      const catalog = this.scenariosCatalog;
      if (!catalog?.scenarios?.length) return;
      const nav = $('scenarios-nav');
      nav.replaceChildren();
      const activeId = this.selectedScenarioId || catalog.default_scenario;
      for (const card of catalog.scenarios) {
        const li = element('li');
        const btn = element('button', null, 'menu-btn role-link scenario-link');
        btn.type = 'button';
        btn.dataset.scenarioId = card.id;
        const active = card.id === activeId;
        if (active) btn.setAttribute('aria-current', 'true');
        btn.classList.toggle('active', active);
        btn.append(
          element('span', card.title),
          element('span', card.difficulty_label, 'scenario-link-diff'),
        );
        btn.onclick = () => this.selectScenario(card.id);
        li.append(btn);
        nav.append(li);
      }

      const card = this.scenarioCard(activeId) || catalog.scenarios[0];
      if (!card) return;
      const photo = $('scenario-photo');
      photo.src = `assets/scenarios/${encodeURIComponent(card.id)}.jpg`;
      photo.alt = card.title;
      $('scenario-meta').textContent = `${card.difficulty_label} · Смета ${formatNumber.format(card.project_cost_millions)} млн ₽ · Резервы ${formatNumber.format(card.total_reserves_millions)} млн ₽`;
      $('scenario-title').textContent = card.title;
      $('scenario-tagline').textContent = card.tagline;
      $('scenario-prologue').textContent = card.prologue_ui;
      $('scenario-dilemma').textContent = card.dilemma_ui;

      const numbers = $('scenario-numbers');
      numbers.replaceChildren();
      const addRow = (dt, dd) => {
        const row = element('div');
        row.append(element('dt', dt), element('dd', dd));
        numbers.append(row);
      };
      addRow('Смета реконструкции', `${formatNumber.format(card.project_cost_millions)} млн ₽`);
      addRow('Суммарные резервы сторон', `${formatNumber.format(card.total_reserves_millions)} млн ₽`);
      for (const roleId of roleDisplayOrder) {
        const budget = card.budgets_millions?.[roleId];
        if (budget === undefined) continue;
        const name = this.game?.scenario?.roles?.find((r) => r.id === roleId)?.name || roleDefaultNames[roleId];
        addRow(`Резерв: ${name}`, `${formatNumber.format(budget)} млн ₽`);
      }

      const condWrap = $('scenario-conditions-wrap');
      const condList = $('scenario-conditions');
      condList.replaceChildren();
      const conds = card.aggravating_conditions_ui || [];
      condWrap.hidden = !conds.length;
      for (const text of conds) condList.append(element('li', text));
    }

    async playSelectedScenario() {
      const btn = $('play-scenario-btn');
      await this.act(async () => {
        btn.setAttribute('aria-busy', 'true');
        btn.disabled = true;
        try {
          if (!this.scenariosCatalog) await this.loadScenarios();
          const chosenId = this.selectedScenarioId || this.preferredScenarioId();
          localStorage.setItem(selectedScenarioKey, chosenId);
          if (this.game && this.game.status === 'draft') {
            this.draft.scenarioId = chosenId;
            this.syncSettingsToScenario();
            this.saveDraft();
            if (this.selectedRole) this.selectRole(this.selectedRole);
            this.navigate('settings');
            return;
          }
          if (this.game) this.clear();
          const key = sessionStorage.getItem(createKey) || requestKey();
          sessionStorage.setItem(createKey, key);
          const snapshot = await api('', 'POST', undefined, key);
          sessionStorage.removeItem(createKey);
          this.selectedScenarioId = chosenId;
          this.apply(snapshot, true);
          this.navigate('settings');
        } finally {
          btn.disabled = false;
          btn.removeAttribute('aria-busy');
        }
      });
    }

    clear(keepDraft = false) {
      clearTimeout(this.pollTimer);
      this.finishSpeechReveal();
      const id = this.game?.game_id || sessionStorage.getItem(savedGame) || localStorage.getItem(savedGame);
      if (id && !keepDraft) localStorage.removeItem(draftKey(id));
      if (id) {
        try {
          sessionStorage.removeItem(analysisKey(id));
          sessionStorage.removeItem(analysisRoleKey(id));
        } catch { /* Analysis can run with storage disabled. */ }
      }
      sessionStorage.removeItem(savedGame);
      if (localStorage.getItem(savedGame) === id) localStorage.removeItem(savedGame);
      this.game = this.draft = this.calibratedRoleSchema = null;
      this.pollRefresh = false;
      this.cursor = 0;
      this.messages.clear();
      this.rounds.clear();
      this.analysisResults.clear();
      this.analysisFailures.clear();
      this.questionnaireReviews.clear();
      this.analysisRequest = null;
      $('analysis-role').replaceChildren();
      $('analysis-roles-nav').replaceChildren();
      $('analysis-summary').replaceChildren();
      $('analysis-preview-quotes').replaceChildren();
      $('analysis-result').replaceChildren();
      $('debate-feed').replaceChildren();
      $('protocol-panel').replaceChildren();
      $('live-votes').replaceChildren();
      $('final-votes').replaceChildren();
      $('final-metrics').replaceChildren();
      $('final-metrics').hidden = true;
      $('final-ovos-body').replaceChildren();
      $('final-ovos-details').open = false;
      $('final-ovos-details').hidden = true;
      $('final-cases').replaceChildren();
      $('final-cases').hidden = true;
      $('final-fates').replaceChildren();
      $('final-fates').hidden = true;
      $('final-protocol-body').replaceChildren();
      $('final-text-content').replaceChildren();
      $('consequence-photo').removeAttribute('src');
      $('journal-archive').open = false;
      $('final-protocol').open = false;
      $('live-journal').prepend($('journal-content'));
      this.notice('game-error');
      this.notice('setup-mode');
    }

    async restore() {
      if (window.location.hash === '#instruction') this.screen('instruction');
      const gameId = sessionStorage.getItem(savedGame) || localStorage.getItem(savedGame);
      if (gameId) {
        this.restoring = true;
        try {
          this.apply(await api(`/${gameId}`), true);
        } catch (error) {
          this.handleError(error);
        } finally {
          this.restoring = false;
        }
      } else {
        this.route();
      }
    }

    route() {
      const location = window.location.hash.slice(1);
      if (location === 'instruction' || location === 'start') {
        this.screen(location);
      } else if (location === 'scenarios' && (!this.game || this.game.status === 'draft')) {
        void this.openScenariosScreen();
      } else if (this.game) {
        const stage = this.gameScreen();
        if (location === 'assistant' && this.game.status === 'completed') this.screen('assistant');
        else if (location === 'debate' && this.game.status === 'completed') this.screen('debate');
        else if (location === 'journal-archive' && stage === 'final' && this.messages.size) this.openArchive();
        else this.navigate(stage);
      } else if (location === 'settings' && !this.restoring) {
        void this.act(async () => {
          const key = sessionStorage.getItem(createKey) || requestKey();
          sessionStorage.setItem(createKey, key);
          const snapshot = await api('', 'POST', undefined, key);
          sessionStorage.removeItem(createKey);
          this.apply(snapshot, true);
        });
      } else if (!this.restoring) {
        this.screen('start');
      }
    }

    gameScreen() {
      return this.game.status === 'draft' ? 'settings' : this.game.status === 'running' ? 'debate' : 'final';
    }

    navigate(name) {
      if (window.location.hash !== `#${name}`) history.replaceState(null, '', `#${name}`);
      this.screen(name);
    }

    openArchive(item = $('journal-archive').querySelector('summary')) {
      this.screen('final', 'debate');
      $('journal-archive').open = true;
      item.focus({ preventScroll: true });
      item.scrollIntoView({ block: 'center' });
    }

    screen(name, page = name) {
      const previous = this.currentPage;
      const previousScreen = this.currentScreen;
      this.currentScreen = name;
      this.currentPage = page;
      if (name !== 'debate') this.finishSpeechReveal();
      const journal = $('journal-content');
      if (name === 'debate' && journal.parentElement !== $('live-journal')) {
        $('live-journal').prepend(journal);
      } else if (name === 'final' && journal.parentElement !== $('journal-archive')) {
        $('debate-feed').querySelectorAll('.speech-new').forEach((item) => item.classList.remove('speech-new'));
        $('journal-archive').append(journal);
      }
      if (name !== 'settings' && $('auto-settings-dialog').open) {
        $('auto-settings-dialog').close('cancel');
      }

      document.querySelector('.screen-frame').dataset.currentScreen = name;
      for (const view of document.querySelectorAll('.screen-view')) {
        const match = view.dataset.screenView === name;
        view.hidden = !match;
        view.classList.toggle('active', match);
      }
      for (const menu of document.querySelectorAll('.menu-view')) {
        const match = menu.dataset.menuView === name;
        menu.hidden = !match;
        menu.classList.toggle('active', match);
      }

      const video = $('instruction-video');
      if (name === 'instruction') video.play().catch(() => {});
      else video.pause();

      const stage = this.game ? this.gameScreen() : 'scenarios';
      if (name === 'start') {
        const link = $('start-link');
        link.href = `#${stage}`;
        const labels = {
          settings: 'ПРОДОЛЖИТЬ НАСТРОЙКУ',
          debate: 'ВЕРНУТЬСЯ К ДЕБАТАМ',
          final: 'К РЕЗУЛЬТАТУ',
        };
        link.textContent = this.game ? labels[stage] : 'ИГРАТЬ';
      }
      if (name === 'instruction') {
        const link = $('rules-return');
        link.href = `#${stage}`;
        const labels = {
          settings: 'К АНКЕТАМ',
          debate: 'К ДЕБАТАМ',
          final: 'К РЕЗУЛЬТАТУ',
        };
        link.textContent = this.game ? labels[stage] : 'ИГРАТЬ';
      }
      if (name === 'assistant') this.resumeAnalysis();

      if (previousScreen !== name || previous !== page) {
        $('main-info-col').scrollTop = 0;
        window.scrollTo(0, 0);
        if (previous) {
          const heading = document.querySelector(`[data-menu-view="${name}"] h1`);
          if (heading) {
            heading.tabIndex = -1;
            heading.focus({ preventScroll: true });
          }
        }
      }
    }

    apply(snapshot, recover = false) {
      if (!recover && this.game?.game_id !== snapshot.game_id) return;
      if (!recover && snapshot.last_event_id < this.game.last_event_id) return;
      const previous = this.game;
      this.game = snapshot;
      sessionStorage.setItem(savedGame, snapshot.game_id);
      localStorage.setItem(savedGame, snapshot.game_id);
      if (recover) this.cursor = snapshot.last_event_id;
      for (const message of snapshot.messages) this.append(message);

      if (snapshot.status === 'draft' && (!previous || !this.draft)) this.initSettings();
      if (snapshot.status === 'running' || snapshot.status === 'completed') this.renderDebate();
      if (['completed', 'cancelled', 'failed'].includes(snapshot.status)) this.renderResult();
      this.route();
      if (recover && snapshot.status === 'running') this.schedulePoll();
    }

    initSettings() {
      const settings = this.game.settings;
      const stored = localStorage.getItem(draftKey(this.game.game_id));
      let savedDraft;
      try { savedDraft = JSON.parse(stored); } catch (_) { savedDraft = null; }
      this.notice('setup-mode');
      const automatic = settings.setup_mode === 'automatic';
      const scenarioId = savedDraft?.scenarioId
        || this.selectedScenarioId
        || settings.scenario_id
        || this.game.scenario.scenario_id
        || localStorage.getItem(selectedScenarioKey)
        || 'boiling_point';
      this.selectedScenarioId = scenarioId;
      this.draft = savedDraft?.answers ? { ...savedDraft, scenarioId } : {
        mode: automatic ? 'automatic' : 'manual',
        usedDefaults: automatic,
        scenarioId,
        answers: Object.fromEntries(this.roles.map(({ id }) => [
          id, settings.roles.find((role) => role.role_id === id)?.answers || {},
        ])),
      };
      this.syncSettingsToScenario();
      const selected = this.roles.find(({ id }) => this.draft.selectedRole === id);
      this.selectRole(selected?.id || this.roles[0].id);
      if (!this.scenariosCatalog) {
        const gameId = this.game.game_id;
        void this.loadScenarios().then(() => {
          if (this.game?.game_id !== gameId || this.game?.status !== 'draft' || !this.draft) return;
          this.syncSettingsToScenario();
          this.saveDraft();
          if (!this.selectedRole) return;
          const form = $('role-settings');
          if (form?.contains(document.activeElement)) {
            this.renderRoleBriefing(this.selectedRole);
            this.updateBudgetFieldsInPlace(this.selectedRole);
            this.renderSettingsNav();
          } else {
            this.selectRole(this.selectedRole);
          }
        }).catch(() => {});
      }
    }

    updateBudgetFieldsInPlace(roleId) {
      const schema = this.calibratedRoleSchema || this.game?.scenario?.role_settings_schema;
      const reserve = schema?.[roleId]?.pledged_rub_max;
      const headerSpan = $('role-settings')?.querySelector('.funding-section .question-group-heading span');
      if (headerSpan && Number.isInteger(reserve)) {
        headerSpan.textContent = `${formatNumber.format(reserve / 1_000_000)} млн ₽`;
      }
      const capField = this.questionnaires?.[roleId]?.fields?.find((f) => f.id === 'max_money');
      const number = $('question-max_money');
      if (!capField?.number_range || !number) return;
      const { minimum, maximum, unit } = capField.number_range;
      number.min = minimum;
      number.max = maximum;
      const wrapper = number.closest('.range-question');
      const slider = wrapper?.querySelector('input[type="range"]');
      if (slider) {
        slider.min = minimum;
        slider.max = maximum;
      }
      const limits = wrapper?.querySelector('.range-limits');
      if (limits?.children?.length === 2) {
        limits.children[0].textContent = `${minimum} ${unit}`;
        limits.children[1].textContent = `${maximum} ${unit}`;
      }
      const value = this.draft?.answers?.[roleId]?.max_money;
      if (Number.isInteger(value)) {
        number.value = value;
        if (slider) {
          slider.value = value;
          const fraction = maximum === minimum ? 0 : (value - minimum) / (maximum - minimum);
          slider.style.setProperty('--fill', `${fraction * 100}%`);
        }
        number.removeAttribute('aria-invalid');
      }
    }

    syncSettingsToScenario() {
      const baseQ = structuredClone(this.game.scenario.questionnaires);
      const baseSchema = structuredClone(this.game.scenario.role_settings_schema || {});
      const scenarioId = this.draft?.scenarioId || this.game.scenario.scenario_id;
      const prevScenarioId = this.draft?.activeBudgetScenarioId;
      if (this.draft && prevScenarioId && prevScenarioId !== scenarioId) {
        this.draft.maxMoneyByScenario = this.draft.maxMoneyByScenario || {};
        this.draft.maxMoneyByScenario[prevScenarioId] = Object.fromEntries(
          Object.keys(baseQ)
            .filter((roleId) => Number.isInteger(this.draft.answers?.[roleId]?.max_money))
            .map((roleId) => [roleId, this.draft.answers[roleId].max_money]),
        );
      }
      const card = this.scenarioCard(scenarioId);
      if (card?.budgets_millions) {
        const savedForScenario = this.draft?.maxMoneyByScenario?.[scenarioId];
        for (const roleId of Object.keys(baseQ)) {
          const budget = card.budgets_millions[roleId];
          if (budget === undefined) continue;
          if (baseSchema[roleId]) baseSchema[roleId].pledged_rub_max = budget * 1_000_000;
          const capField = baseQ[roleId]?.fields?.find((f) => f.id === 'max_money');
          if (capField?.number_range) {
            capField.number_range.maximum = budget;
            capField.label = `Потолок собственного взноса в смету (резерв роли: ${formatNumber.format(budget)} млн ₽)`;
            if (baseQ[roleId].defaults) baseQ[roleId].defaults.max_money = budget;
            if (this.draft?.answers?.[roleId]) {
              const restored = savedForScenario?.[roleId];
              if (Number.isInteger(restored)) {
                this.draft.answers[roleId].max_money = Math.min(restored, budget);
              } else {
                const prevCap = this.draft.answers[roleId].max_money;
                if (Number.isInteger(prevCap) && prevCap > budget) {
                  this.draft.answers[roleId].max_money = budget;
                }
              }
            }
          }
        }
        if (this.draft) this.draft.activeBudgetScenarioId = scenarioId;
      }
      this.questionnaires = baseQ;
      this.calibratedRoleSchema = baseSchema;
    }

    renderRoleBriefing(roleId) {
      const box = $('role-briefing');
      if (!box) return;
      const scenarioId = this.draft?.scenarioId || this.game?.scenario?.scenario_id;
      const card = this.scenarioCard(scenarioId);
      const brief = card?.role_briefings?.[roleId];
      if (!card || !brief) {
        box.hidden = true;
        box.replaceChildren();
        return;
      }
      box.hidden = false;
      const top = element('div', null, 'role-briefing-top');
      top.append(
        element(
          'span',
          `Сценарий «${card.title}» (${card.difficulty_label}) · Смета ${formatNumber.format(card.project_cost_millions)} млн ₽`,
          'role-briefing-meta',
        ),
      );
      const switchLink = element('a', 'Сменить сценарий', 'role-briefing-switch');
      switchLink.href = '#scenarios';
      top.append(switchLink);

      const goal = element('h2', `Цель: ${brief.goal_title_ui}`, 'role-briefing-goal');
      goal.id = 'briefing-goal-title';
      const hook = element('p', brief.hook_ui, 'role-briefing-hook');
      const kpi = element('p', brief.kpi_goal_ui, 'role-briefing-kpi');
      const focusParts = brief.focus_metrics?.length
        ? `Ориентиры: ${brief.focus_metrics.join(' · ')}. `
        : '';
      const hint = element('p', `${focusParts}Агенты этого брифинга не видят — переведите цель в настройки профиля ниже.`, 'role-briefing-focus');
      box.replaceChildren(top, goal, hook, kpi, hint);
    }

    saveDraft() {
      localStorage.setItem(draftKey(this.game.game_id), JSON.stringify(this.draft));
    }

    requestDefaults(roleId = this.selectedRole) {
      const dialog = $('auto-settings-dialog');
      if (dialog.open || this.busy || this.game?.status !== 'draft') return;
      const roleAnswers = this.draft.answers[roleId] || {};
      const hasRoleAnswers = Object.values(roleAnswers).some((value) => value !== undefined && value !== '');
      if (hasRoleAnswers) {
        this.pendingAutoRole = roleId;
        $('auto-dialog-copy').textContent = `Готовые настройки заменят текущие ответы в анкете «${this.roleName(roleId)}».`;
        dialog.returnValue = '';
        dialog.showModal();
      } else {
        this.fillDefaults(roleId);
      }
    }

    fillDefaults(roleId = this.selectedRole) {
      if (this.game?.status !== 'draft' || !roleId) return;
      const defaults = this.questionnaires?.[roleId]?.defaults;
      if (!defaults) return;
      this.draft.answers[roleId] = { ...defaults };
      this.draft.mode = 'manual';
      this.draft.usedDefaults = true;
      this.draft.selectedRole = this.selectedRole;
      this.saveDraft();
      this.selectRole(this.selectedRole);
    }

    missingQuestion(roleId) {
      const answers = this.draft.answers[roleId];
      return this.questionnaires[roleId].fields.find((field) => field.required
        && !validQuestionValue(field, answers[field.id]));
    }

    selectRole(roleId) {
      this.selectedRole = roleId;
      this.draft.selectedRole = roleId;
      this.notice('settings-error');
      this.renderRoleBriefing(roleId);
      const form = $('role-settings');
      const role = this.roles.find(({ id }) => id === roleId);
      const heading = element('h2', role.name, 'questionnaire-title');
      heading.id = 'questionnaire-title';
      heading.tabIndex = -1;
      const header = element('header', null, 'questionnaire-heading');
      header.append(heading);
      if (role.interest) header.append(element('p', role.interest));
      form.replaceChildren(header);
      this.renderQuestions(form, roleId);
      this.renderSettingsNav();
    }

    renderSettingsNav() {
      const nav = $('roles-nav');
      if (!nav.children.length || nav.firstChild.dataset.game !== this.game.game_id) {
        nav.replaceChildren();
        for (const role of this.roles) {
          const row = element('li');
          row.dataset.game = this.game.game_id;
          const button = element('button', null, 'menu-btn role-link');
          button.type = 'button';
          button.dataset.roleId = role.id;
          const mark = element('span', '', 'role-check');
          mark.setAttribute('aria-hidden', 'true');
          const indicator = element('span', '', 'sr-only');
          button.append(element('span', role.name), mark, indicator);
          button.onclick = () => {
            this.selectRole(role.id);
            this.saveDraft();
            $('main-info-col').scrollTop = 0;
          };
          const submenu = element('div', null, 'role-submenu');
          submenu.hidden = true;
          const autoBtn = element('button', 'АВТОНАСТРОЙКА', 'menu-btn role-auto-btn');
          autoBtn.type = 'button';
          autoBtn.dataset.autoRole = role.id;
          autoBtn.onclick = () => this.requestDefaults(role.id);
          submenu.append(autoBtn);
          row.append(button, submenu);
          nav.append(row);
        }
      }
      let completed = 0;
      for (const [index, role] of this.roles.entries()) {
        const row = nav.children[index];
        const button = row.querySelector('.role-link');
        const submenu = row.querySelector('.role-submenu');
        const active = this.selectedRole === role.id;
        if (active) button.setAttribute('aria-current', 'true');
        else button.removeAttribute('aria-current');
        button.classList.toggle('active', active);
        if (submenu) submenu.hidden = !active;
        const complete = !this.missingQuestion(role.id);
        if (complete) completed++;
        button.querySelector('.role-check').textContent = complete ? '✓' : '';
        button.lastChild.textContent = complete ? ', анкета заполнена' : '';
      }
      const progress = $('settings-progress');
      const count = `Анкеты: ${completed} / ${this.roles.length}`;
      if (progress.textContent !== count) progress.textContent = count;
      progress.setAttribute('aria-label', `Анкет заполнено: ${completed} из ${this.roles.length}`);
      const meter = $('settings-meter');
      meter.hidden = false;
      meter.max = this.roles.length;
      meter.value = completed;
      $('setup-card').dataset.state = this.draft.mode === 'automatic' ? 'ready' : 'idle';
      const message = this.draft.mode === 'automatic'
        ? 'Настройки пяти сторон готовы. Можно запускать партию.'
        : this.draft.usedDefaults
          ? 'Автонастройка применена.'
          : '';
      this.notice('setup-mode', message);
      $('next-role').hidden = this.selectedRole === this.roles.at(-1).id;
    }

    renderQuestions(form, roleId) {
      const answers = this.draft.answers[roleId];
      const budget = element('section', null, 'questionnaire-section funding-section');
      const budgetHeader = element('header', null, 'question-group-heading');
      const schema = this.calibratedRoleSchema || this.game.scenario.role_settings_schema;
      const reserve = schema?.[roleId]?.pledged_rub_max;
      budgetHeader.append(element('h3', 'Бюджет стороны'));
      if (Number.isInteger(reserve)) budgetHeader.append(element('span', `${formatNumber.format(reserve / 1_000_000)} млн ₽`));
      budget.append(budgetHeader);

      const terms = element('section', null, 'questionnaire-section');
      terms.append(element('header', null, 'question-group-heading'));
      terms.firstChild.append(element('h3', 'Стратегия переговоров'));

      for (const question of this.questionnaires[roleId].fields) {
        const value = answers[question.id];
        const funding = Object.hasOwn(fundingLabels, question.id)
          || (roleId === 'city_administration' && question.id === 'water_supply');
        const group = funding ? budget : terms;
        const update = (answer) => {
          if (answer === undefined) delete answers[question.id];
          else answers[question.id] = answer;
          this.draft.mode = 'manual';
          this.renderSettingsNav();
        };
        if (question.number_range) {
          this.settingRange(group, question, value, update);
        } else if (question.options.length) {
          this.settingOptions(group, roleId, question, value, update);
        } else {
          const input = Object.assign(element('textarea'), { value: value ?? '', rows: 3, maxLength: 6000 });
          input.placeholder = 'Ваши аргументы или условия';
          input.required = question.required;
          this.settingField(group, question.label, question.id, input, (field) => update(field.value), question.hint);
        }
      }
      if (budget.childElementCount > 1) form.append(budget);
      form.append(terms);
    }

    settingRange(form, question, value, update) {
      const { minimum, maximum, unit } = question.number_range;
      const id = `question-${question.id}`;
      const wrapper = element('div', null, 'question range-question');
      const label = element('label', fundingLabels[question.id] || question.label, 'range-label');
      label.htmlFor = id;
      label.id = `${id}-label`;
      const number = Object.assign(element('input'), {
        id, type: 'number', min: minimum, max: maximum, step: 1, inputMode: 'numeric',
        required: question.required, value: value ?? '',
      });
      number.dataset.path = question.id;
      const slider = Object.assign(element('input'), { type: 'range', min: minimum, max: maximum, step: 1 });
      slider.setAttribute('aria-labelledby', label.id);
      if (question.hint) {
        const hint = element('p', question.hint, 'question-hint');
        hint.id = `${id}-hint`;
        slider.setAttribute('aria-describedby', hint.id);
        number.setAttribute('aria-describedby', hint.id);
        wrapper.append(label, hint);
      } else {
        wrapper.append(label);
      }
      const control = element('div', null, 'range-control');
      const track = element('div', null, 'range-track');
      const limits = element('div', null, 'range-limits');
      limits.append(element('span', `${minimum} ${unit}`), element('span', `${maximum} ${unit}`));
      track.append(slider, limits);
      const exact = element('div', null, 'range-amount');
      exact.append(number, element('span', unit));
      control.append(track, exact);
      wrapper.append(control);
      form.append(wrapper);

      const reflect = (answer) => {
        slider.value = answer ?? minimum;
        const fraction = maximum === minimum ? 0 : (slider.valueAsNumber - minimum) / (maximum - minimum);
        slider.style.setProperty('--fill', `${fraction * 100}%`);
        slider.setAttribute('aria-valuetext', answer === undefined
          ? `Без ответа, от ${minimum} до ${maximum} ${unit}`
          : `${slider.value} ${unit}`);
        if (answer === undefined || validQuestionValue(question, answer)) number.removeAttribute('aria-invalid');
        else number.setAttribute('aria-invalid', 'true');
      };
      const save = (answer) => {
        this.clearFieldError(number);
        reflect(answer);
        update(answer);
        this.saveDraft();
      };
      slider.oninput = () => {
        number.value = slider.value;
        save(slider.valueAsNumber);
      };
      number.oninput = () => save(number.value === '' ? undefined : number.valueAsNumber);
      reflect(value);
    }

    settingOptions(form, roleId, question, value, update) {
      const wrapper = element('div', null, 'question');
      const group = element('fieldset', null, 'question-option-group');
      const id = `question-${roleId}-${question.id}`;
      group.append(element('legend', question.label));
      if (question.hint) {
        const hint = element('p', question.hint, 'question-hint');
        hint.id = `${id}-hint`;
        group.setAttribute('aria-describedby', hint.id);
        group.append(hint);
      }
      const options = element('div', null, 'question-options');
      for (const [index, option] of question.options.entries()) {
        const input = Object.assign(element('input'), {
          type: 'radio', name: id, id: `${id}-${index}`, value: String(index),
          checked: Object.is(option.value, value), required: question.required,
        });
        input.dataset.path = question.id;
        const label = element('label', null, 'question-option');
        const copy = element('span', option.label);
        if (roleId === 'city_administration' && question.id === 'water_supply' && typeof option.value === 'boolean') {
          const details = element('small', option.label.match(/\(([^()]*)\)$/)?.[1] || option.label);
          copy.textContent = option.value ? 'Включить подвоз' : 'Без подвоза воды';
          copy.append(details);
        }
        label.append(input, copy);
        options.append(label);
        input.onchange = () => {
          this.clearFieldError(input);
          update(option.value);
          this.saveDraft();
        };
      }
      group.append(options);
      wrapper.append(group);
      form.append(wrapper);
    }

    settingField(form, text, path, field, update, hint) {
      const wrapper = element('div', null, 'question');
      const label = element('label', text);
      field.id = `question-${path}`;
      field.dataset.path = path;
      label.htmlFor = field.id;
      wrapper.append(label);
      if (hint) {
        const description = element('p', hint, 'question-hint');
        description.id = `${field.id}-hint`;
        field.setAttribute('aria-describedby', description.id);
        wrapper.append(description);
      }
      wrapper.append(field);
      form.append(wrapper);
      field.oninput = () => {
        this.clearFieldError(field);
        update(field);
        this.saveDraft();
      };
    }

    clearFieldError(field) {
      const question = field.closest('.question');
      const invalid = question?.querySelector('[aria-invalid]');
      invalid?.removeAttribute('aria-invalid');
      invalid?.removeAttribute('aria-errormessage');
      question?.querySelector('.field-error')?.remove();
      this.notice('settings-error');
    }

    settingsError(roleId, path, message) {
      this.selectRole(roleId);
      const fields = Array.from($('role-settings').elements).filter((item) => item.dataset.path === path);
      const field = fields.find((item) => item.checked) || fields[0];
      if (field) {
        const feedback = element('p', message, 'field-error');
        feedback.id = 'field-error';
        feedback.setAttribute('role', 'alert');
        field.closest('.question').append(feedback);
        field.setAttribute('aria-invalid', 'true');
        field.setAttribute('aria-errormessage', feedback.id);
      } else {
        this.notice('settings-error', message);
      }
      this.lockSettings(false);
      (field || $('questionnaire-title')).focus();
    }

    async start() {
      const id = this.game.game_id;
      const editingSettings = () => this.currentScreen === 'settings' &&
        this.game?.game_id === id && this.game.status === 'draft';
      this.notice('settings-error');
      for (const { id: roleId } of this.roles) {
        const missing = this.missingQuestion(roleId);
        if (!missing) continue;
        const bounds = missing.number_range;
        const message = bounds
          ? `Введите целое число от ${bounds.minimum} до ${bounds.maximum} ${bounds.unit}.`
          : `Ответьте на обязательные вопросы анкеты «${this.roleName(roleId)}».`;
        this.settingsError(roleId, missing.id, message);
        return;
      }
      const scenarioId = this.draft.scenarioId || this.game.scenario.scenario_id;
      const payload = this.draft.mode === 'automatic'
        ? { mode: 'automatic', scenario_id: scenarioId }
        : { mode: 'manual', scenario_id: scenarioId, answers: this.draft.answers };
      let saved;
      try {
        saved = await api(`/${id}/settings`, 'PUT', payload);
      } catch (error) {
        const issue = error.field_errors?.[0];
        const path = issue?.path || [];
        const answersIndex = path.indexOf('answers');
        const roleId = answersIndex === -1 ? null : path[answersIndex + 1];
        if (this.roles.some(({ id: known }) => known === roleId)) {
          const field = path.slice(answersIndex + 2).join('.');
          this.settingsError(roleId, field, issue.message);
          return;
        }
        if (error.status !== 409) throw error;
        this.apply(await api(`/${id}`), true);
        throw error;
      }
      if (!editingSettings()) return;

      $('submit-settings-btn').textContent = 'ЗАПУСКАЕМ…';
      try {
        await this.command('/start', undefined, { 'X-Settings-Revision': String(saved.last_event_id) });
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        const current = await api(`/${id}`);
        if (current.status === 'draft' || JSON.stringify(current.settings) !== JSON.stringify(saved.settings)) throw error;
        this.apply(current, true);
      }
      localStorage.removeItem(draftKey(id));
    }

    async command(path, body, headers) {
      const id = this.game.game_id;
      try {
        const snapshot = await api(`/${id}${path}`, 'POST', body, undefined, headers);
        this.apply(snapshot);
      } catch (error) {
        if (error.status === 409) this.apply(await api(`/${id}`));
        throw error;
      } finally {
        if (this.game?.game_id === id && this.game.status === 'running') this.schedulePoll();
      }
    }

    schedulePoll(delay = 650) {
      clearTimeout(this.pollTimer);
      this.pollTimer = setTimeout(() => this.poll(), delay);
    }

    async poll() {
      const id = this.game?.game_id;
      if (!id || this.game.status !== 'running' || this.polling === id) return;
      this.polling = id;
      let delay = 650;
      try {
        const page = await api(`/${id}/events?after=${this.cursor}`);
        if (this.game?.game_id !== id) return;
        const live = this.currentScreen === 'debate' && !document.hidden;
        const latest = this.latestSpeech();
        const infoCol = $('main-info-col');
        const limitBottom = Math.min(window.innerHeight, infoCol.getBoundingClientRect().bottom);
        const following = live && (!latest || latest.getBoundingClientRect().bottom <= limitBottom + 48);
        const newest = live && page.events.findLast((event) => event.type === 'message.created'
          && !this.messages.has(event.payload.message_id));
        let added = 0;
        for (const event of page.events) {
          if (event.type === 'message.created') {
            if (this.append(event.payload, {
              animationDelay: live ? Math.min(added * 65, 195) : null,
              reveal: event === newest,
              follow: following,
            })) added++;
          } else {
            this.pollRefresh = true;
          }
        }
        if (added && following) {
          this.scrollToSpeech($('current-speaker').hidden ? this.latestSpeech() : $('current-speaker'));
        }
        this.cursor = page.next_cursor;
        if (page.has_more) delay = 0;
        else if (this.pollRefresh) {
          const snapshot = await api(`/${id}`);
          if (this.game?.game_id !== id) return;
          this.apply(snapshot);
          this.pollRefresh = false;
        }
      } catch (error) {
        if (this.game?.game_id !== id) return;
        delay = 2000;
        if (error.code === 'EVENT_CURSOR_EXPIRED') {
          try {
            const snapshot = await api(`/${id}`);
            if (this.game?.game_id === id) this.apply(snapshot, true);
          } catch (refreshError) {
            if (this.game?.game_id === id) this.handleError(refreshError);
          }
        } else if (error.status === 404) {
          this.handleError(error);
        }
      } finally {
        if (this.polling === id) this.polling = null;
        if (this.game?.game_id === id && this.game.status === 'running') this.schedulePoll(delay);
      }
    }

    latestSpeech() {
      return [...this.messages.values()].at(-1)?.item;
    }

    scrollToSpeech(item) {
      if (!item) return;
      const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const infoCol = $('main-info-col');
      const box = infoCol.getBoundingClientRect();
      const position = item.getBoundingClientRect();
      const topLimit = Math.max(0, box.top);
      const bottomLimit = Math.min(window.innerHeight, box.bottom);
      if (position.bottom > bottomLimit || position.top < topLimit) {
        item.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'nearest' });
      }
    }

    append(message, { animationDelay = null, reveal = false, follow = false } = {}) {
      if (this.messages.has(message.message_id)) return false;
      const number = this.messages.size + 1;
      const phase = message.phase;
      let list = this.rounds.get(phase);
      if (!list) {
        const round = element('section', null, 'journal-round');
        round.append(element('h2', phaseLabels[phase] || 'Выступления', 'journal-round-title'));
        list = element('ol', null, 'round-messages');
        list.start = number;
        round.append(list);
        $('debate-feed').append(round);
        this.rounds.set(phase, list);
      }
      const entry = element('li');
      const item = element('article', null, 'speech-item');
      item.dataset.roleId = message.role_id;
      if (message.skipped) item.classList.add('speech-skipped');
      if (animationDelay !== null) {
        item.classList.add('speech-new');
        item.style.setProperty('--speech-delay', `${animationDelay}ms`);
        item.addEventListener('animationend', () => item.classList.remove('speech-new'), { once: true });
      }
      item.tabIndex = -1;
      const heading = element('div', null, 'speech-heading');
      heading.append(element('h3', this.roleName(message.role_id), 'speech-role'));
      const text = element('p', publicText(message.content), 'speech-text');
      item.append(heading, text);
      entry.append(item);
      list.append(entry);
      this.messages.set(message.message_id, { item, number });
      this.renderJournalCount();
      if (reveal) {
        this.finishSpeechReveal();
        if (!message.skipped) this.revealSpeech(item, text, follow);
      }
      return true;
    }

    revealSpeech(item, paragraph, follow) {
      const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
      const content = paragraph.textContent;
      const ends = Array.from(content.matchAll(/\S+\s*/gu), (word) => word.index + word[0].length);
      if (motion.matches || ends.length < 5) return;

      paragraph.setAttribute('aria-busy', 'true');
      item.classList.add('speech-revealing');
      const reveal = { item, paragraph, content, frame: null };
      this.speechReveal = reveal;
      const begin = performance.now();
      const duration = Math.max(520, Math.min(2800, (ends.length - 2) * 42));
      let visible = 2;
      paragraph.textContent = content.slice(0, ends[visible - 1]);
      const show = (now) => {
        if (this.speechReveal !== reveal) return;
        const elapsed = Math.max(0, now - begin);
        if (elapsed >= duration || motion.matches || document.hidden) {
          this.finishSpeechReveal();
          return;
        }
        const next = 2 + Math.floor((ends.length - 2) * elapsed / duration);
        if (next > visible) {
          const infoCol = $('main-info-col');
          const bottomLimit = Math.min(window.innerHeight, infoCol.getBoundingClientRect().bottom);
          const bottom = item.getBoundingClientRect().bottom;
          paragraph.textContent = content.slice(0, ends[next - 1]);
          visible = next;
          if (follow && bottom <= bottomLimit + 32 && item.getBoundingClientRect().bottom > bottomLimit) {
            item.scrollIntoView({ behavior: 'instant', block: 'end' });
          }
        }
        reveal.frame = requestAnimationFrame(show);
      };
      reveal.frame = requestAnimationFrame(show);
    }

    finishSpeechReveal() {
      if (!this.speechReveal) return;
      const { item, paragraph, content, frame } = this.speechReveal;
      cancelAnimationFrame(frame);
      paragraph.textContent = content;
      paragraph.removeAttribute('aria-busy');
      item.classList.remove('speech-revealing');
      this.speechReveal = null;
    }

    renderJournalCount() {
      const count = this.messages.size;
      $('empty-journal').hidden = !!count || !!this.game.current_role_id;
      $('latest-speech').hidden = !count;
      $('archive-count').textContent = `(${count})`;
    }

    renderDebate() {
      const game = this.game;
      const actions = game.available_actions;
      const completed = game.status === 'completed';
      this.renderJournalCount();
      const pause = game.pause_state === 'requested' ? ' · Пауза запрошена' : game.pause_state === 'paused' ? ' · Пауза' : '';
      $('phase-title').textContent = completed
        ? 'Заседание завершено'
        : (phaseLabels[game.phase] || 'Подготовка участников') + pause;
      const hasCompletedResult = completed && Boolean(game.result);
      $('newspaper-action').hidden = !hasCompletedResult;
      $('debate-open-final').hidden = !hasCompletedResult;

      const speaker = $('current-speaker');
      speaker.hidden = !game.current_role_id;
      if (game.current_role_id && speaker.dataset.roleId !== game.current_role_id) {
        speaker.dataset.roleId = game.current_role_id;
        speaker.replaceChildren(element('strong', this.roleName(game.current_role_id)), element('small'));
      }
      if (game.current_role_id) {
        const caption = game.pause_state !== 'none'
          ? 'Пауза'
          : game.phase === 'voting'
            ? 'Голосует'
            : 'Готовит реплику';
        const status = speaker.querySelector('small');
        if (status.textContent !== caption) status.textContent = caption;
      }

      $('pause-btn').textContent = game.pause_state === 'none' ? 'ПАУЗА' : 'ПРОДОЛЖИТЬ';
      $('pause-btn').hidden = !actions.includes('pause') && !actions.includes('continue');
      $('stop-btn').hidden = !actions.includes('cancel');

      this.renderProtocol($('protocol-panel'));
      this.renderVotes($('live-votes'));
    }

    renderProtocol(container, withTitle = true) {
      const { protocol } = this.game;
      container.hidden = !protocol;
      container.replaceChildren();
      if (!protocol) return;
      if (withTitle) container.append(element('h2', `Протокол №${protocol.version}`));
      const items = element('dl', null, 'protocol-list');
      for (const item of protocol.items) {
        const value = conditionValue(item.item_id, item.value);
        const group = element('div');
        group.append(element('dt', item.item_id === 'guilt' ? 'Ответственность за аварию' : item.title));
        if (value != null) group.append(element('dd', value));
        if (item.funding.length) {
          const funding = element('dl', null, 'funding-list');
          for (const share of item.funding) {
            const row = element('div');
            row.append(
              element('dt', this.roleName(share.role_id)),
              element('dd', `${formatNumber.format(share.amount_rub)} ₽`),
            );
            funding.append(row);
          }
          const details = element('dd');
          details.append(funding);
          group.append(details);
        }
        items.append(group);
      }
      container.append(items);
      if (protocol.ovos_status || protocol.warnings?.length) {
        const ovosBlock = element('div', null, 'protocol-ovos');
        ovosBlock.append(element('h3', 'Проверка ОВОС и санитарный статус'));
        if (protocol.ovos_status) {
          const summary = element('dl', null, 'protocol-list');
          const ovosRow = element('div');
          ovosRow.append(element('dt', 'Риск оспаривания ОВОС'), element('dd', protocol.ovos_status.ovos_risk_label));
          const healthRow = element('div');
          healthRow.append(element('dt', 'Санитарный риск'), element('dd', protocol.ovos_status.health_risk_label));
          summary.append(ovosRow, healthRow);
          if (protocol.ovos_status.repeat_accident_risk_pct != null) {
            const accRow = element('div');
            accRow.append(
              element('dt', 'Риск повторной аварии (10 лет)'),
              element('dd', `${protocol.ovos_status.repeat_accident_risk_pct}% (${protocol.ovos_status.repeat_accident_label})`),
            );
            summary.append(accRow);
          }
          ovosBlock.append(summary);
          if (protocol.ovos_status.criteria?.length) {
            ovosBlock.append(element('h4', 'Критерии ОВОС', 'ovos-subtitle'));
            const criteriaList = element('dl', null, 'protocol-list');
            for (const item of protocol.ovos_status.criteria) {
              const row = element('div');
              row.append(
                element('dt', item.label),
                element('dd', item.passed ? 'OK' : `РИСК — ${item.detail}`, item.passed ? '' : 'metric-alert'),
              );
              criteriaList.append(row);
            }
            ovosBlock.append(criteriaList);
          }
        }
        if (protocol.warnings?.length) {
          ovosBlock.append(element('h4', 'Замечания процедуры', 'ovos-subtitle'));
          const warnList = element('dl', null, 'protocol-list ovos-warnings-list');
          for (const text of protocol.warnings) {
            const row = element('div');
            const colon = text.indexOf(':');
            if (colon > 0 && colon < 56) {
              row.append(
                element('dt', text.slice(0, colon).trim()),
                element('dd', text.slice(colon + 1).trim()),
              );
            } else {
              row.append(element('dt', 'Риск'), element('dd', text));
            }
            warnList.append(row);
          }
          ovosBlock.append(warnList);
        }
        container.append(ovosBlock);
      }
    }

    renderRealCases(container, result) {
      const urlMatch = result.image_url?.match(/\/([a-z0-9_]+)\.png(?:$|\?)/i)?.[1];
      const outcomeId = (urlMatch && realCityCases[urlMatch] && urlMatch)
        || outcomeIdByTitle.get(result.outcome_title);
      const cases = outcomeId ? realCityCases[outcomeId] : null;
      container.replaceChildren();
      container.hidden = !cases?.length;
      if (!cases?.length) return;
      container.append(element('h2', 'Похожие кейсы в городах России'));
      const list = element('dl', null, 'real-cases-list');
      for (const item of cases) {
        const row = element('div');
        row.append(element('dt', item.city), element('dd', item.summary));
        list.append(row);
      }
      container.append(list);
    }

    renderFinalFates(container, result) {
      const fates = result.role_fates;
      container.replaceChildren();
      container.hidden = !fates || typeof fates !== 'object';
      if (container.hidden) return;

      const roleOrder = ['industrial_holding', 'city_administration', 'regional_government', 'city_residents', 'environmental_ngo'];
      const cards = [];
      const formatSignedMln = (value) => {
        const num = Number(value || 0);
        const sign = num > 0 ? '+' : num < 0 ? '−' : '';
        return `${sign}${formatNumber.format(Math.abs(num))} млн ₽`;
      };

      for (const roleId of roleOrder) {
        const fate = fates[roleId];
        if (!fate) continue;
        const tone = ['danger', 'warning', 'success', 'neutral'].includes(fate.tone) ? fate.tone : 'neutral';
        const card = element('article', null, `fate-card fate-tone-${tone}`);
        const top = element('div', null, 'fate-top');
        top.append(
          element('h3', this.roleName(roleId), 'fate-role'),
          element('p', fate.title, 'fate-title'),
        );
        if (fate.status_label && fate.status_label !== fate.title) {
          top.append(element('p', fate.status_label, 'fate-status'));
        }
        top.append(element('p', fate.summary, 'fate-summary'));
        if (fate.tags?.length) {
          top.append(element('p', fate.tags.join(' · '), 'fate-tags-line'));
        }
        card.append(top);

        const footer = element('footer', null, 'fate-footer');
        if (fate.kpi_mln != null) {
          const benefit = element('div', null, 'fate-benefit');
          benefit.append(
            element('span', 'Личная выгода', 'fate-benefit-label'),
            element('span', formatSignedMln(fate.kpi_mln), `fate-benefit-value${Number(fate.kpi_mln) < 0 ? ' metric-alert' : ''}`),
          );
          footer.append(benefit);
        }
        const swatch = element('span', '', `fate-swatch fate-swatch-${tone}`);
        swatch.setAttribute('role', 'img');
        swatch.setAttribute('aria-label', fate.tone_label || tone);
        swatch.setAttribute('title', fate.tone_label || tone);
        footer.append(swatch);
        card.append(footer);
        cards.push(card);
      }

      if (!cards.length) {
        container.hidden = true;
        return;
      }
      container.append(element('h2', 'Судьба сторон'));
      const grid = element('div', null, 'fates-grid');
      grid.append(...cards);
      container.append(grid);
    }

    renderFinalMetrics(container, result) {
      const { metrics, kpis, ovos_review: ovos } = result;
      container.replaceChildren();
      container.hidden = !metrics && !kpis;
      if (!metrics && !kpis) return;

      const formatSignedMln = (value) => {
        const num = Number(value || 0);
        const sign = num > 0 ? '+' : num < 0 ? '−' : '';
        return `${sign}${formatNumber.format(Math.abs(num))} млн ₽`;
      };
      const formatSignedInt = (value) => {
        const num = Number(value || 0);
        const sign = num > 0 ? '+' : num < 0 ? '−' : '';
        return `${sign}${formatNumber.format(Math.abs(num))}`;
      };

      if (metrics) {
        container.append(element('h2', 'Итоги за 10 лет'));
        const list = element('dl', null, 'protocol-list');
        const addRow = (label, value, cls = '') => {
          const row = element('div');
          row.append(element('dt', label), element('dd', value, cls));
          list.append(row);
        };
        const h = metrics.health;
        const m = metrics.migration;
        const e = metrics.esg;
        const p = metrics.political;
        const acc = ovos?.repeat_accident;
        addRow('Потеряли здоровье', `${formatNumber.format(h.lost_health)} чел.`);
        addRow('Тяжёлые / летальные исходы', `${formatNumber.format(h.deaths)} чел. (${h.death_rate_pct}%)`);
        addRow('Медико-экономический ущерб', `${formatNumber.format(h.health_damage_mln)} млн ₽`);
        addRow('Чистая миграция', `${formatSignedInt(m.net_migration)} чел.`);
        addRow('Капитализация города', `${m.city_capital_pct > 0 ? '+' : ''}${String(m.city_capital_pct).replace('.', ',')}% (${formatSignedMln(m.city_capital_delta_mln)})`);
        addRow('ESG-капитализация холдинга', formatSignedMln(e.esg_delta_mln));
        addRow('Статус мэра', p.mayor_status);
        addRow('Статус губернатора', p.governor_status);
        if (acc && acc.risk_pct != null) {
          const verdict = acc.rolled
            ? (acc.occurred ? 'произошла' : 'не произошла')
            : 'не разыграна';
          addRow(
            'Повторная авария',
            `${acc.risk_pct}% (${acc.label}) — ${verdict}`,
            acc.occurred ? 'metric-alert' : '',
          );
        }
        const protest = ovos?.protest_risk;
        if (protest && protest.risk_pct != null) {
          const verdict = protest.rolled
            ? (protest.occurred ? 'произошли' : 'не произошли')
            : 'не разыграны';
          addRow(
            'Протесты и иски',
            `${protest.risk_pct}% (${protest.label}) — ${verdict}`,
            protest.occurred ? 'metric-alert' : '',
          );
        }
        container.append(list);
      }

      if (kpis) {
        container.append(element('h3', 'Личная выгода сторон'));
        const roleOrder = ['industrial_holding', 'city_administration', 'regional_government', 'city_residents', 'environmental_ngo'];
        const hasScenario = roleOrder.some((roleId) => kpis[roleId]?.scenario_delta_mln !== undefined);
        const table = element('table', null, 'metrics-table');
        const head = element('thead');
        const hr = element('tr');
        hr.append(element('th', 'Роль'), element('th', 'Личная выгода (10 лет)'));
        if (hasScenario) hr.append(element('th', 'Эффект сценария'));
        head.append(hr);
        table.append(head);
        const body = element('tbody');
        for (const roleId of roleOrder) {
          const kpi = kpis[roleId];
          if (!kpi) continue;
          const tr = element('tr');
          const kpiCls = Number(kpi.total_mln) < 0 ? 'metric-alert' : '';
          tr.append(
            element('td', this.roleName(roleId)),
            element('td', formatSignedMln(kpi.total_mln), `num ${kpiCls}`.trim()),
          );
          if (hasScenario) {
            const sVal = kpi.scenario_delta_mln;
            const sCls = Number(sVal) < 0 ? 'metric-alert' : '';
            tr.append(element('td', sVal != null ? formatSignedMln(sVal) : '—', `num ${sCls}`.trim()));
          }
          body.append(tr);
        }
        table.append(body);
        container.append(table);
      }
    }

    renderFinalOvosDetails(details, body, result) {
      const { public_discussion_protocol: rows, ovos_review: ovos, kpis } = result;
      body.replaceChildren();
      const hasContent = Boolean(rows?.length || ovos || kpis);
      details.hidden = !hasContent;
      if (!hasContent) return;

      const formatSignedMln = (value) => {
        const num = Number(value || 0);
        const sign = num > 0 ? '+' : num < 0 ? '−' : '';
        return `${sign}${formatNumber.format(Math.abs(num))} млн ₽`;
      };

      if (rows?.length) {
        body.append(element('h3', 'Протокол общественных обсуждений (ОВОС)'));
        const table = element('table', null, 'metrics-table');
        const head = element('thead');
        const hr = element('tr');
        hr.append(element('th', 'Критерий'), element('th', 'Статус'), element('th', 'Комментарий'));
        head.append(hr);
        table.append(head);
        const tbody = element('tbody');
        for (const row of rows) {
          const tr = element('tr');
          tr.append(element('td', row.criterion), element('td', row.status), element('td', row.note));
          tbody.append(tr);
        }
        table.append(tbody);
        body.append(table);
      }

      if (ovos) {
        const notes = [];
        for (const t of ovos.challenge?.triggers || []) {
          notes.push(`Оспаривание ОВОС: ${t.label} (+${t.delay_months} мес., штраф HLD −${t.fine_mln} млн ₽).`);
        }
        if (ovos.pdk_breach?.breached) {
          notes.push(`Срыв ПДК: ${(ovos.pdk_breach.reasons || []).join('; ')} (штраф HLD −${ovos.pdk_breach.fine_mln} млн ₽).`);
        }
        const acc = ovos.repeat_accident;
        if (acc?.rolled) {
          notes.push(
            `Проверка повторной аварии (seed ${acc.seed}): риск ${acc.risk_pct}% — ${acc.occurred ? 'произошла (+20% к потерям здоровья, штраф HLD −100 млн ₽)' : 'не произошла'}.`,
          );
        }
        const formatImpact = (val, unit = ' млн ₽', signed = true) => {
          const num = Number(val);
          if (!Number.isFinite(num) || num === 0) return null;
          const prefix = num < 0 ? '−' : (signed ? '+' : '');
          return `${prefix}${Math.abs(num)}${unit}`;
        };
        const formatEventEffects = (item) => {
          const parts = [];
          for (const [field, label] of [
            ['fine_holding_mln', 'HLD'],
            ['fine_region_mln', 'REG'],
            ['fine_admin_mln', 'ADM'],
          ]) {
            const val = Number(item?.[field] || 0);
            if (val) parts.push(`${label} −${Math.abs(val)} млн ₽`);
          }
          const esgText = formatImpact(item?.esg_penalty_mln);
          if (esgText) parts.push(`ESG ${esgText}`);
          const migText = formatImpact(item?.migration_penalty, ' чел.');
          if (migText) parts.push(`миграция ${migText}`);
          return parts.join(', ');
        };
        const protest = ovos.protest_risk;
        if (protest?.rolled && protest.risk_pct > 0) {
          notes.push(
            `Проверка протестов и исков (seed ${protest.seed}): риск ${protest.risk_pct}% (${protest.label}) — ${protest.occurred ? `произошли (${formatEventEffects(protest)})` : 'не произошли'}.`,
          );
        }
        const sabs = ovos.sabotages || {};
        for (const item of Object.values(sabs)) {
          if (!item?.triggered) continue;
          const title = item.title || 'Кризисное событие';
          const reason = item.reason ? `: ${item.reason}` : '';
          const effects = formatEventEffects(item);
          notes.push(`${title}${reason}${effects ? ` (${effects})` : ''}.`);
        }
        if (notes.length) {
          body.append(element('h3', 'Сработавшие события и проверки'));
          const ul = element('ul', null, 'protocol-warnings');
          for (const text of notes) ul.append(element('li', text));
          body.append(ul);
        }
      }

      if (kpis) {
        body.append(element('h3', 'Слагаемые KPI по ролям'));
        const roleOrder = ['industrial_holding', 'city_administration', 'regional_government', 'city_residents', 'environmental_ngo'];
        for (const roleId of roleOrder) {
          const kpi = kpis[roleId];
          if (!kpi?.breakdown?.length) continue;
          const wrap = element('div', null, 'kpi-breakdown');
          wrap.append(element('h4', `${this.roleName(roleId)}: ${formatSignedMln(kpi.total_mln)}`));
          const dl = element('dl', null, 'protocol-list');
          for (const item of kpi.breakdown) {
            const row = element('div');
            row.append(
              element('dt', item.label),
              element('dd', formatSignedMln(item.value_mln), Number(item.value_mln) < 0 ? 'metric-alert' : ''),
            );
            dl.append(row);
          }
          for (const eff of kpi.scenario_effects || []) {
            if (eff.triggered) continue;
            const row = element('div');
            row.append(
              element('dt', `Условия сценария: ${eff.label}`),
              element('dd', '0 млн ₽'),
            );
            dl.append(row);
          }
          wrap.append(dl);
          body.append(wrap);
        }
      }
    }

    renderVotes(container) {
      const { vote_summary: summary, protocol_status: status } = this.game;
      container.hidden = !summary;
      container.replaceChildren();
      if (!summary) return;
      container.append(element('h2', 'Голосование'));
      const statusLabel = status === 'accepted'
        ? 'Протокол принят'
        : status === 'rejected'
          ? 'Протокол не принят'
          : 'Итоги голосования';
      container.append(element('p', statusLabel, 'vote-status'));
      const counts = element('dl', null, 'vote-totals');
      for (const [key, label] of [['for', 'За'], ['against', 'Против'], ['abstain', 'Воздерж.']]) {
        const total = element('div');
        total.append(element('dt', label), element('dd', summary[key]));
        counts.append(total);
      }
      container.append(counts);
      const votes = element('dl', null, 'vote-list');
      for (const vote of summary.votes) {
        const row = element('div');
        row.dataset.roleId = vote.role_id;
        row.append(element('dt', this.roleName(vote.role_id)), element('dd', voteLabels[vote.vote] || vote.vote, `vote-${vote.vote}`));
        votes.append(row);
      }
      container.append(votes);
    }

    renderResult() {
      const game = this.game;
      const result = game.result;
      $('result-title').textContent = {
        completed: 'ЧТО СТАЛО ЧЕРЕЗ 10 ЛЕТ',
        cancelled: 'ПАРТИЯ ОТМЕНЕНА',
        failed: 'ПАРТИЯ ПРЕРВАНА',
      }[game.status];
      const cancelled = game.status === 'cancelled';
      this.notice(
        'result-state-copy',
        cancelled
          ? (this.messages.size ? 'Сохранённые реплики доступны в журнале ниже.' : 'Заседание завершилось до первой реплики.')
          : '',
      );
      $('finish-game').textContent = result ? 'ЗАВЕРШИТЬ' : 'К НАЧАЛУ';
      this.notice('result-error', game.error?.message);
      $('retry-result').hidden = !game.available_actions.includes('retry_result');
      $('final-heading').hidden = !result;
      $('final-sidebar').hidden = !result && !game.protocol && !game.vote_summary;

      this.renderVotes($('final-votes'));
      $('final-protocol').hidden = !game.protocol;
      if (game.protocol) {
        const forecastLabel = game.forecast ? ' и прогноз' : '';
        $('final-protocol-title').textContent = `Протокол №${game.protocol.version}${forecastLabel}`;
        this.renderProtocol($('final-protocol-body'), false);
      }
      if (result) {
        $('outcome-title').textContent = result.outcome_title;
        const horizonText = result.period_months === 120
          ? 'Город через 10 лет'
          : `Город через ${result.period_months} мес.`;
        $('newspaper-horizon').textContent = result.scenario_title
          ? `${result.scenario_title} · ${horizonText}`
          : horizonText;
        $('final-photo').hidden = !result.image_url;
        if (result.image_url) $('consequence-photo').src = result.image_url;
        else $('consequence-photo').removeAttribute('src');
        const paragraphs = (result.herald_text || '').trim().split(/\n\s*\n/).filter(Boolean);
        $('final-text-content').replaceChildren(...paragraphs.map((paragraph) => element('p', paragraph)));
        this.renderRealCases($('final-cases'), result);
        this.renderFinalFates($('final-fates'), result);
        this.renderFinalMetrics($('final-metrics'), result);
        this.renderFinalOvosDetails($('final-ovos-details'), $('final-ovos-body'), result);
      } else {
        $('final-photo').hidden = true;
        $('consequence-photo').removeAttribute('src');
        $('final-text-content').replaceChildren();
        $('final-cases').replaceChildren();
        $('final-cases').hidden = true;
        $('final-fates').replaceChildren();
        $('final-fates').hidden = true;
        $('final-metrics').replaceChildren();
        $('final-metrics').hidden = true;
        $('final-ovos-body').replaceChildren();
        $('final-ovos-details').hidden = true;
      }
      const hasMessages = this.messages.size > 0;
      $('journal-archive').hidden = !hasMessages;
      $('open-archive-link').hidden = !hasMessages;
      $('assistant-archive-link').hidden = !hasMessages;
      this.renderJournalCount();

      $('analysis-panel').hidden = game.status !== 'completed';
      $('open-assistant').hidden = game.status !== 'completed';
      if (game.status === 'completed' && !$('analysis-role').options.length) {
        $('analysis-role').replaceChildren(...this.roles.map((role) => new Option(role.name, role.id)));
        this.renderAssistantRolesNav();
        try {
          const saved = JSON.parse(sessionStorage.getItem(analysisKey(game.game_id)) || '[]');
          for (const [roleId, report] of saved) this.analysisResults.set(roleId, report);
          const roleId = sessionStorage.getItem(analysisRoleKey(game.game_id));
          if (this.roles.some((role) => role.id === roleId)) $('analysis-role').value = roleId;
        } catch {
          this.analysisResults.clear();
        }
        this.showAnalysis();
      }
    }

    renderAssistantRolesNav() {
      const nav = $('analysis-roles-nav');
      nav.replaceChildren();
      for (const role of this.roles) {
        const row = element('li');
        const button = element('button', null, 'menu-btn role-link');
        button.type = 'button';
        button.dataset.roleId = role.id;
        const mark = element('span', '', 'role-check');
        mark.setAttribute('aria-hidden', 'true');
        button.append(element('span', role.name), mark);
        button.onclick = () => {
          if (this.analysisRequest) return;
          $('analysis-role').value = role.id;
          $('main-info-col').scrollTop = 0;
          this.resumeAnalysis();
        };
        const submenu = element('div', null, 'role-submenu');
        submenu.hidden = true;
        const analyzeBtn = element('button', 'РАЗОБРАТЬ', 'menu-btn role-auto-btn role-analyze-btn');
        analyzeBtn.type = 'button';
        analyzeBtn.dataset.analyzeRole = role.id;
        analyzeBtn.onclick = () => void this.requestAnalysis();
        submenu.append(analyzeBtn);
        row.append(button, submenu);
        nav.append(row);
      }
    }

    analysisMessages(roleId) {
      return this.game.messages.filter((message) => message.role_id === roleId
        && !message.skipped && message.content.trim());
    }

    resumeAnalysis() {
      const roleId = $('analysis-role').value;
      if (this.questionnaireReviews.get(roleId) === false) this.questionnaireReviews.delete(roleId);
      this.showAnalysis();
      try { sessionStorage.setItem(analysisRoleKey(this.game.game_id), roleId); }
      catch { /* Analysis can run with storage disabled. */ }
      if (this.analysisResults.get(roleId)?.missing_message_ids?.length) void this.requestAnalysis();
    }

    async requestAnalysis() {
      const game = this.game;
      const roleId = $('analysis-role').value;
      if (game?.status !== 'completed' || !roleId || this.analysisRequest || this.analysisFailures.has(roleId)
          || !this.analysisMessages(roleId).length) return;
      let previous = this.analysisResults.get(roleId);
      if (previous && !previous.missing_message_ids?.length) return;
      const request = { retrying: Boolean(previous) };
      this.analysisRequest = request;
      this.showAnalysis();
      let complete = false;
      try {
        for (const [attempt, delay] of analysisRetryDelays.entries()) {
          if (delay) {
            request.retrying = true;
            this.showAnalysis();
            await new Promise((resolve) => setTimeout(resolve, delay));
          }
          if (this.analysisRequest !== request) return;
          const input = { role_id: roleId };
          if (previous?.missing_message_ids?.length) input.message_ids = previous.missing_message_ids;
          if (attempt === analysisRetryDelays.length - 1) input.complete_from_journal = true;
          let report;
          try {
            report = await api(`/${game.game_id}/analysis`, 'POST', input);
          } catch (error) {
            if (this.analysisRequest !== request) return;
            if (error.status && error.status < 500 && ![408, 429].includes(error.status)) break;
            continue;
          }
          if (this.analysisRequest !== request) return;
          previous = mergeAnalysis(previous, report);
          this.analysisResults.set(roleId, previous);
          try { sessionStorage.setItem(analysisKey(game.game_id), JSON.stringify([...this.analysisResults])); }
          catch { /* Keep the report in memory when browser storage is unavailable. */ }
          complete = !previous.missing_message_ids?.length;
          if (complete) break;
        }
      } finally {
        if (this.analysisRequest === request) {
          if (!complete) this.analysisFailures.add(roleId);
          this.analysisRequest = null;
          this.showAnalysis();
          if (complete && document.activeElement?.classList?.contains('role-analyze-btn')) {
            $('analysis-result-title')?.focus();
          }
        }
      }
    }

    showAnalysis() {
      const roleId = $('analysis-role').value;
      const report = this.analysisResults.get(roleId);
      const messages = this.analysisMessages(roleId);
      const pending = this.analysisRequest;
      const failed = this.analysisFailures.has(roleId);
      const complete = Boolean(report && !report.missing_message_ids?.length);
      const ready = complete && !pending;
      const answers = this.game.settings.roles.find((role) => role.role_id === roleId)?.answers;
      const canReviewQuestionnaire = answers && Object.keys(answers).length > 0;
      const questionnaireOnly = canReviewQuestionnaire && (failed || !messages.length);
      const actionText = !messages.length
        ? 'НЕТ РЕПЛИК'
        : pending
          ? 'ГОТОВИМ РАЗБОР…'
          : complete
            ? 'РАЗБОР ГОТОВ'
            : failed
              ? 'РАЗБОР ЗАВЕРШЁН'
              : 'РАЗОБРАТЬ';

      $('analysis-role').disabled = Boolean(pending);

      for (const item of $('analysis-roles-nav').children) {
        const button = item.querySelector('.role-link');
        const submenu = item.querySelector('.role-submenu');
        const analyzeBtn = item.querySelector('.role-analyze-btn');
        const itemRoleId = button.dataset.roleId;
        const active = itemRoleId === roleId;
        if (active) button.setAttribute('aria-current', 'true');
        else button.removeAttribute('aria-current');
        button.classList.toggle('active', active);
        button.disabled = Boolean(pending);
        if (submenu) submenu.hidden = !active;
        if (active && analyzeBtn) {
          analyzeBtn.textContent = actionText;
          analyzeBtn.setAttribute('aria-disabled', String(Boolean(pending || complete || failed || !messages.length)));
          analyzeBtn.setAttribute('aria-busy', String(Boolean(pending)));
        }
        const itemReport = this.analysisResults.get(itemRoleId);
        const done = Boolean(itemReport && !itemReport.missing_message_ids?.length);
        button.querySelector('.role-check').textContent = done ? '✓' : '';
      }

      const status = pending?.retrying
        ? 'Помощник заново готовит недостающие оценки…'
        : pending
          ? 'Помощник читает реплики в журнале…'
          : '';
      this.notice('analysis-status', status);
      this.notice('analysis-error', failed ? 'Помощнику не удалось подготовить полный разбор.' : '');

      const summary = $('analysis-summary');
      if (summary.dataset.roleId !== roleId || !summary.firstChild) {
        summary.dataset.roleId = roleId;
        summary.replaceChildren(
          element('h2', this.roleName(roleId)),
          element('p', 'Разбор всех реплик выбранной стороны и рекомендации на следующую партию.'),
        );
      }

      const preview = $('analysis-preview');
      preview.hidden = ready;
      if (!ready) {
        const quotes = $('analysis-preview-quotes');
        if (quotes.dataset.roleId !== roleId || !quotes.firstChild) {
          quotes.dataset.roleId = roleId;
          quotes.replaceChildren();
          const sources = messages.map((message) => ({ message_id: message.message_id, quote: message.content }));
          if (sources.length) this.appendAnalysisEvidence(quotes, sources, true);
          else quotes.append(element('p', 'У этой стороны нет реплик в журнале.', 'analysis-coverage'));
        }
      }

      const content = $('analysis-result');
      const sourceOpen = content.dataset.roleId === roleId && content.querySelector('.strategy-source')?.open;
      content.dataset.roleId = roleId;
      content.hidden = !ready && !questionnaireOnly;
      content.replaceChildren();
      if (!ready) {
        if (questionnaireOnly) content.append(this.analysisQuestionnaire(roleId));
        return;
      }

      const structured = Boolean(report.findings?.length);
      const title = element('h2', 'Разбор реплик', 'analysis-section-title');
      title.id = 'analysis-result-title';
      title.tabIndex = -1;
      const overview = element('header', null, 'analysis-overview');
      overview.append(title);
      content.append(overview);
      const body = element('div', null, 'analysis-body');
      if (report.message_ids || structured) {
        if (report.message_ids) {
          overview.append(element(
            'p',
            `Разобрано ${report.findings.length} из ${report.message_ids.length} реплик.`,
            'analysis-coverage',
          ));
        }
        const findings = element('div', null, 'analysis-findings');
        findings.append(...report.findings.map((finding) => this.analysisFinding(finding)));
        body.append(findings);
      } else {
        const legacy = element('section', null, 'analysis-card');
        legacy.append(element('h3', 'Разбор хода'), element('p', publicText(report.observation || report.paragraph)));
        this.appendAnalysisEvidence(legacy, report.references, Boolean(report.observation));
        body.append(legacy);
      }
      if (canReviewQuestionnaire) {
        body.append(this.analysisQuestionnaire(roleId));
      } else if (report.suggested_strategy && report.strategy_excerpt) {
        body.append(this.analysisStrategy(report, roleId, sourceOpen));
      }
      content.append(body);
    }

    analysisFinding(finding) {
      const card = element('section', null, 'analysis-card analysis-finding');
      card.dataset.verdict = finding.verdict;
      const heading = element('header', null, 'finding-header');
      const move = this.messages.get(finding.references[0].message_id);
      const verdictLabel = { keep: 'Удачный ход', improve: 'Можно улучшить', neutral: 'Наблюдение' };
      heading.append(
        element('h3', move ? `Реплика ${move.number}` : 'Ход стороны'),
        element('span', verdictLabel[finding.verdict], 'finding-verdict'),
      );
      card.append(heading, element('p', publicText(finding.observation), 'finding-observation'));
      this.appendAnalysisEvidence(card, finding.references, true);
      if (finding.next_reply) {
        const alternative = element('div', null, 'finding-alternative');
        const label = finding.verdict === 'improve' ? 'Что можно было сказать' : 'Как продолжить';
        alternative.append(element('h4', label), element('p', publicText(finding.next_reply)));
        card.append(alternative);
      }
      return card;
    }

    appendAnalysisEvidence(container, references, showQuote) {
      const list = element('ul', null, 'analysis-quotes');
      for (const reference of references) {
        const source = this.messages.get(reference.message_id);
        if (!source && !showQuote) continue;
        const row = element('li');
        if (source) {
          const author = this.roleName(source.item.dataset.roleId);
          const meta = `Реплика ${source.number} · ${author}`;
          const caption = 'Открыть в журнале';
          const button = element('button', null, 'source-link');
          button.type = 'button';
          button.setAttribute('aria-label', `${caption}. ${meta}`);
          button.append(element('span', meta, 'source-meta'));
          if (showQuote) {
            const quote = publicText(reference.quote);
            button.setAttribute('aria-description', quote);
            button.append(element('span', quote, 'source-quote'));
          }
          button.append(element('span', caption, 'source-caption'));
          button.onclick = () => {
            history.pushState(null, '', '#journal-archive');
            this.openArchive(source.item);
          };
          row.append(button);
        } else {
          row.append(element('blockquote', publicText(reference.quote)));
        }
        list.append(row);
      }
      if (list.childElementCount) container.append(list);
    }

    async loadQuestionnaireReview(roleId) {
      const gameId = this.game.game_id;
      this.questionnaireReviews.set(roleId, null);
      const review = await api(`/${gameId}/analysis/questionnaire/${encodeURIComponent(roleId)}`).catch(() => false);
      if (this.game?.game_id !== gameId) return;
      this.questionnaireReviews.set(roleId, review);
      if (this.currentScreen === 'assistant' && $('analysis-role').value === roleId) this.showAnalysis();
    }

    analysisQuestionnaire(roleId) {
      const section = element('section', null, 'analysis-card analysis-strategy');
      section.setAttribute('aria-labelledby', 'questionnaire-review-title');
      const title = element('h3', 'Что изменить в анкете');
      title.id = 'questionnaire-review-title';
      section.append(title);

      const review = this.questionnaireReviews.get(roleId);
      if (review === undefined) void this.loadQuestionnaireReview(roleId);
      if (!review) {
        const status = element(
          'p',
          review === false ? 'Не удалось загрузить рекомендации по анкете.' : 'Подбираем ответы для следующей партии…',
          'analysis-coverage',
        );
        status.setAttribute('role', 'status');
        section.append(status);
        return section;
      }
      if (review.context) section.append(element('p', review.context, 'analysis-coverage'));
      const recommendations = element('div', null, 'questionnaire-review');
      for (const item of review.items) {
        const entry = element('div', null, 'questionnaire-advice');
        entry.append(element('h4', item.question));
        const current = element('div', null, 'strategy-original');
        current.append(element('dt', 'Выбранный ответ'), element('dd', item.chosen));
        const next = element('div', null, 'strategy-proposal');
        next.append(
          element('dt', item.chosen === item.suggested ? 'Сохранить этот ответ' : 'В следующей партии'),
          element('dd', item.suggested),
        );
        const answers = element('dl');
        answers.append(current, next);
        entry.append(answers, element('p', item.reason));
        recommendations.append(entry);
      }
      section.append(recommendations);
      return section;
    }

    analysisStrategy(report, roleId, sourceOpen) {
      const card = element('section', null, 'analysis-card analysis-strategy');
      card.setAttribute('aria-labelledby', 'strategy-adjustment-title');
      const title = element('h3', 'Правка стратегии');
      title.id = 'strategy-adjustment-title';
      const excerpt = publicText(report.strategy_excerpt);
      const original = element('div', null, 'strategy-original');
      original.append(element('dt', 'В сыгранной партии'), element('dd', excerpt));
      const proposal = element('div', null, 'strategy-proposal');
      proposal.append(element('dt', 'В следующей партии'), element('dd', publicText(report.suggested_strategy)));
      const changes = element('dl');
      changes.append(original, proposal);
      card.append(title, changes);
      const strategy = publicText(this.game.settings.roles.find((role) => role.role_id === roleId)?.strategy ?? '');
      const start = excerpt ? strategy.indexOf(excerpt) : -1;
      if (start !== -1) {
        const prompt = element('pre');
        prompt.append(strategy.slice(0, start), element('mark', excerpt), strategy.slice(start + excerpt.length));
        const disclosure = element('details', null, 'strategy-source');
        disclosure.open = Boolean(sourceOpen);
        disclosure.append(element('summary', 'Открыть исходную стратегию'), prompt);
        card.append(disclosure);
      }
      return card;
    }
  }

  document.addEventListener('DOMContentLoaded', async () => {
    try {
      const response = await fetch('/api/v1/auth/me', { cache: 'no-store' });
      if (response.ok || response.status === 404) {
        new GameApp(response.ok);
      } else if (response.status === 401) {
        window.location.replace('/auth.html');
      } else {
        throw new Error('Проверка входа недоступна.');
      }
    } catch {
      const notice = $('game-error');
      notice.textContent = 'Не удалось проверить вход. Обновите страницу.';
      notice.hidden = false;
    }
  });
})();
