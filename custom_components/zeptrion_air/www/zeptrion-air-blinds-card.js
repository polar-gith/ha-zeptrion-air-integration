// Escape text before it is placed into innerHTML (element content or a
// quoted attribute value), so card config cannot inject markup.
function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Scene S1-S4 of a blind or light: press its "Scene SN" button entity (a standard
// Home Assistant entity on the same device); if that button is missing or disabled,
// fall back to the integration's own action. Dashboards need no changes either way.
function zeptrionSceneButton(hass, entityId, scene) {
  const entities = (hass && hass.entities) || {};
  const own = entities[entityId];
  if (!own || !own.device_id) return undefined;
  const match = Object.values(entities).find(
    (entry) =>
      entry.platform === 'zeptrion_air' &&
      entry.device_id === own.device_id &&
      entry.translation_key === `scene_s${scene}` &&
      String(entry.entity_id).startsWith('button.') &&
      hass.states[entry.entity_id] &&
      hass.states[entry.entity_id].state !== 'unavailable'
  );
  return match ? match.entity_id : undefined;
}

function zeptrionRecallScene(hass, entityId, scene) {
  const button = zeptrionSceneButton(hass, entityId, scene);
  if (button) {
    hass.callService('button', 'press', { entity_id: button });
  } else if (String(entityId).startsWith('cover.')) {
    hass.callService('zeptrion_air', `blind_recall_s${scene}`, { entity_id: entityId });
  } else {
    hass.callService('zeptrion_air', 'light_recall_scene', { entity_id: entityId, scene });
  }
}

// Button tooltips of the blinds card, by the user's language (English otherwise).
const ZEPTRION_CARD_TEXTS = {
  en: { up: 'Open', step_up: 'Step up', stop: 'Stop', step_down: 'Step down', down: 'Close', scene: 'Scene' },
  de: { up: 'Öffnen', step_up: 'Schritt hoch', stop: 'Stopp', step_down: 'Schritt runter', down: 'Schliessen', scene: 'Szene' },
  fr: { up: 'Ouvrir', step_up: 'Pas vers le haut', stop: 'Arrêt', step_down: 'Pas vers le bas', down: 'Fermer', scene: 'Scène' },
  it: { up: 'Apri', step_up: 'Passo su', stop: 'Stop', step_down: 'Passo giù', down: 'Chiudi', scene: 'Scena' },
};

function zeptrionCardTexts(hass) {
  const language = String((hass && ((hass.locale && hass.locale.language) || hass.language)) || 'en').split('-')[0];
  return ZEPTRION_CARD_TEXTS[language] || ZEPTRION_CARD_TEXTS.en;
}

class ZeptrionAirBlindsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
  }
  
  setConfig(config) {
    if (!window.__zeptrionAirBlindsCardWarned) {
      window.__zeptrionAirBlindsCardWarned = true;
      console.warn(
        'Zeptrion Air Blinds Card is deprecated and will be removed in a future version. ' +
          'Use a tile card with the feature "Zeptrion scenes S1–S4" (custom:zeptrion-air-scenes).'
      );
    }
    if (!config.entity) {
      throw new Error('You need to define a cover entity');
    }
    
    // Scene buttons press the blind's "Scene SN" button (fallback: zeptrion_air.blind_recall_sN).
    // scene1_entity ... scene4_entity (button entities) are still honoured if set.
    this.config = { ...config };
    
    this.render();
  }
  
  set hass(hass) {
    this._hass = hass;
    this.updateCard();
  }
  
  render() {
    
    if (!this.config) {
      this.shadowRoot.innerHTML = '<div>No config set</div>';
      return;
    }
    
    const scenes = [1, 2, 3, 4]
      .map((n) => `<button class="btn scene" id="scene${n}-btn">${n}</button>`)
      .join('');
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { padding: 10px 12px 12px; }
        .head { display: flex; align-items: center; gap: 10px; min-height: 36px; }
        .badge {
          width: 36px; height: 36px; border-radius: 50%; flex: none;
          display: flex; align-items: center; justify-content: center;
          color: var(--state-cover-active-color, var(--primary-color));
          background: color-mix(in srgb, var(--state-cover-active-color, var(--primary-color)) 18%, transparent);
          --mdc-icon-size: 20px;
        }
        .badge.closed { color: var(--secondary-text-color); background: var(--secondary-background-color); }
        .text { min-width: 0; flex: 1; line-height: 18px; }
        .name { font-size: 14px; font-weight: 500; color: var(--primary-text-color);
                white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .state { font-size: 12px; color: var(--secondary-text-color); }
        .row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
        .group { display: flex; flex: 5 1 180px; gap: 2px; padding: 2px; border-radius: 12px;
                 background: var(--secondary-background-color); }
        .group.scenes { flex: 4 1 140px; }
        .btn {
          flex: 1; height: 36px; min-width: 0; border: none; border-radius: 10px; padding: 0;
          background: transparent; color: var(--primary-text-color); cursor: pointer;
          display: flex; align-items: center; justify-content: center;
          font: 500 14px/1 var(--ha-font-family-body, inherit); --mdc-icon-size: 20px;
          transition: background-color 0.15s ease, color 0.15s ease;
        }
        .btn:hover { background: color-mix(in srgb, var(--primary-text-color) 8%, transparent); }
        .btn:active { background: color-mix(in srgb, var(--primary-text-color) 14%, transparent); }
        .btn.step { --mdc-icon-size: 18px; color: var(--secondary-text-color); }
        .btn.active { background: var(--primary-color); color: var(--text-primary-color, #fff); }
        .btn:disabled { opacity: 0.35; cursor: default; background: transparent; }
      </style>
      <ha-card>
        <div class="head">
          <div class="badge" id="badge"><ha-icon id="icon" icon="mdi:window-shutter-open"></ha-icon></div>
          <div class="text">
            <div class="name" id="name">${escapeHtml(this.config.name || this.config.entity)}</div>
            <div class="state" id="state"></div>
          </div>
        </div>
        <div class="row">
          <div class="group">
            <button class="btn" id="up-btn"><ha-icon icon="mdi:arrow-up"></ha-icon></button>
            <button class="btn step" id="tilt-open-btn"><ha-icon icon="mdi:chevron-up"></ha-icon></button>
            <button class="btn" id="stop-btn"><ha-icon icon="mdi:stop"></ha-icon></button>
            <button class="btn step" id="tilt-close-btn"><ha-icon icon="mdi:chevron-down"></ha-icon></button>
            <button class="btn" id="down-btn"><ha-icon icon="mdi:arrow-down"></ha-icon></button>
          </div>
          <div class="group scenes">${scenes}</div>
        </div>
      </ha-card>
    `;

    this.setupEventListeners();
  }

  setupEventListeners() {
    // Standard cover controls
    this.shadowRoot.getElementById('up-btn').addEventListener('click', () => {
      this.callService('cover', 'open_cover');
    });

    this.shadowRoot.getElementById('down-btn').addEventListener('click', () => {
      this.callService('cover', 'close_cover');
    });

    this.shadowRoot.getElementById('stop-btn').addEventListener('click', () => {
      this.callService('cover', 'stop_cover');
    });

    // Custom step controls - call button entities
    this.shadowRoot.getElementById('tilt-open-btn').addEventListener('click', () => {
      this.callService('cover', 'open_cover_tilt');
    });

    this.shadowRoot.getElementById('tilt-close-btn').addEventListener('click', () => {
      this.callService('cover', 'close_cover_tilt');
    });

    // Scene recall buttons - call button entities
    this.shadowRoot.getElementById('scene1-btn').addEventListener('click', () => {
      this.recallScene(1);
    });

    this.shadowRoot.getElementById('scene2-btn').addEventListener('click', () => {
      this.recallScene(2);
    });

    this.shadowRoot.getElementById('scene3-btn').addEventListener('click', () => {
      this.recallScene(3);
    });

    this.shadowRoot.getElementById('scene4-btn').addEventListener('click', () => {
      this.recallScene(4);
    });
  }

  callService(domain, service, data = {}) {
    this._hass.callService(domain, service, {
      entity_id: this.config.entity,
      ...data
    });
  }

  recallScene(scene) {
    const button = this.config[`scene${scene}_entity`];
    if (button) {
      this.pressButton(button);
      return;
    }
    zeptrionRecallScene(this._hass, this.config.entity, scene);
  }

  pressButton(entityId) {
    if (!entityId) {
      console.error('Button entity not configured');
      return;
    }
    
    // Check if entity exists
    if (!this._hass.states[entityId]) {
      console.error(`Button entity ${entityId} not found`);
      return;
    }
    console.log(`Pressing button: ${entityId}`);
    this._hass.callService('button', 'press', {
      entity_id: entityId
    });
  }

  updateCard() {
    if (!this._hass || !this.config || !this.config.entity) return;
    const root = this.shadowRoot;
    const stateObj = this._hass.states[this.config.entity];
    const unavailable = !stateObj || stateObj.state === 'unavailable';
    root.querySelectorAll('button').forEach((b) => { b.disabled = unavailable; });
    const texts = zeptrionCardTexts(this._hass);
    for (const [id, key] of [['up-btn', 'up'], ['tilt-open-btn', 'step_up'], ['stop-btn', 'stop'],
      ['tilt-close-btn', 'step_down'], ['down-btn', 'down']]) {
      this._label(id, texts[key]);
    }
    [1, 2, 3, 4].forEach((n) => this._label(`scene${n}-btn`, `${texts.scene} S${n}`));
    if (!stateObj) {
      root.getElementById('state').textContent = this.config.entity;
      return;
    }
    const attrs = stateObj.attributes || {};
    root.getElementById('name').textContent = this.config.name || attrs.friendly_name || this.config.entity;
    const position = attrs.current_position;
    const label = this._hass.formatEntityState
      ? this._hass.formatEntityState(stateObj)
      : stateObj.state;
    root.getElementById('state').textContent =
      position !== undefined && !['opening', 'closing'].includes(stateObj.state) && stateObj.state !== 'unavailable'
        ? `${label} · ${position} %`
        : label;
    const closed = stateObj.state === 'closed';
    root.getElementById('badge').className = closed ? 'badge closed' : 'badge';
    // venetian blinds (device class blind) get the blinds icon, roller shutters the shutter icon
    const icon = stateObj.attributes.device_class === 'blind'
      ? (closed ? 'mdi:blinds-horizontal-closed' : 'mdi:blinds-horizontal')
      : (closed ? 'mdi:window-shutter' : 'mdi:window-shutter-open');
    root.getElementById('icon').setAttribute?.('icon', icon);
    // a roller shutter has no slats: no tilt buttons
    const tilt = Boolean((stateObj.attributes.supported_features || 0) & 16);
    for (const id of ['tilt-open-btn', 'tilt-close-btn']) {
      const button = root.getElementById(id);
      if (button && button.style) button.style.display = tilt ? '' : 'none';
    }
    root.getElementById('up-btn').classList?.toggle('active', stateObj.state === 'opening');
    root.getElementById('down-btn').classList?.toggle('active', stateObj.state === 'closing');
  }

  _label(id, text) {
    const button = this.shadowRoot.getElementById(id);
    button.title = text;
    if (button.setAttribute) button.setAttribute('aria-label', text);
  }

  getCardSize() {
    return 2;
  }

  getGridOptions() {
    return { columns: 6, min_columns: 6, rows: 2, min_rows: 2 };
  }
  
  static getConfigElement() {
    return document.createElement('zeptrion-air-blinds-card-editor');
  }
  
  static getStubConfig() {
    return {
      entity: 'cover.zeptrion_air_blinds'
    };
  }
}

// Configuration editor
class ZeptrionAirBlindsCardEditor extends HTMLElement {
  setConfig(config) {
    this.config = config;
    this.render();
  }

  render() {
    this.innerHTML = `
      <div style="padding: 16px;">
        <label style="display: block; margin-bottom: 8px;">Cover Entity:</label>
        <input type="text" id="entity" value="${escapeHtml(this.config.entity || '')}" 
               style="width: 100%; margin-bottom: 16px; padding: 8px;" />
        
        <label style="display: block; margin-bottom: 8px;">Name:</label>
        <input type="text" id="name" value="${escapeHtml(this.config.name || '')}" 
               style="width: 100%; margin-bottom: 16px; padding: 8px;" />
        
        <details style="margin-bottom: 16px;">
          <summary style="cursor: pointer; font-weight: bold;">Button Entity Configuration</summary>
          <div style="margin-top: 8px;">
            <p style="font-size: 0.9em; color: #666; margin-bottom: 12px;">
              Button entities are auto-detected based on cover entity name. Override if needed:
            </p>
            
            <label style="display: block; margin-bottom: 4px;">Scene 1 Button:</label>
            <input type="text" id="scene1_entity" value="${escapeHtml(this.config.scene1_entity || '')}" 
                   style="width: 100%; margin-bottom: 8px; padding: 6px;" />
            
            <label style="display: block; margin-bottom: 4px;">Scene 2 Button:</label>
            <input type="text" id="scene2_entity" value="${escapeHtml(this.config.scene2_entity || '')}" 
                   style="width: 100%; margin-bottom: 8px; padding: 6px;" />
            
            <label style="display: block; margin-bottom: 4px;">Scene 3 Button:</label>
            <input type="text" id="scene3_entity" value="${escapeHtml(this.config.scene3_entity || '')}" 
                   style="width: 100%; margin-bottom: 8px; padding: 6px;" />
            
            <label style="display: block; margin-bottom: 4px;">Scene 4 Button:</label>
            <input type="text" id="scene4_entity" value="${escapeHtml(this.config.scene4_entity || '')}" 
                   style="width: 100%; margin-bottom: 8px; padding: 6px;" />
          </div>
        </details>
      </div>
    `;

    this.addEventListener('input', this.configChanged);
  }

  configChanged(ev) {
    const config = {
      ...this.config,
      [ev.target.id]: ev.target.value
    };
    
    const event = new CustomEvent('config-changed', {
      detail: { config },
      bubbles: true,
      composed: true
    });
    this.dispatchEvent(event);
  }
}

// The card can be loaded twice (extra_module_url and Lovelace resource);
// guard against a second define, which would throw.
if (!customElements.get('zeptrion-air-blinds-card')) {
  customElements.define('zeptrion-air-blinds-card', ZeptrionAirBlindsCard);
}
if (!customElements.get('zeptrion-air-blinds-card-editor')) {
  customElements.define('zeptrion-air-blinds-card-editor', ZeptrionAirBlindsCardEditor);
}

// Register the card (once, also if the file is loaded twice)
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === 'zeptrion-air-blinds-card')) {
  window.customCards.push({
    type: 'zeptrion-air-blinds-card',
    name: 'Zeptrion Air Blinds Card (deprecated)',
    description: 'Deprecated: use a tile card with the feature "Zeptrion scenes S1–S4". Kept for existing dashboards.'
  });
}

// ---------------------------------------------------------------------------
// Tile card feature "Zeptrion scenes S1–S4" for Zeptrion Air blinds and lights.
//
//   type: tile
//   entity: cover.living_room_blind
//   features:
//     - type: custom:zeptrion-air-scenes
//
// Presses the "Scene SN" button of the tile's device; if it is missing or disabled,
// blinds call zeptrion_air.blind_recall_s1-s4, lights zeptrion_air.light_recall_scene.
// ---------------------------------------------------------------------------

const ZEPTRION_SCENES = [1, 2, 3, 4];

function zeptrionSceneEntityId(stateObjOrHass, context) {
  // Home Assistant passes (hass, context) since 2025.x, (stateObj) before.
  if (context && context.entity_id) return context.entity_id;
  if (stateObjOrHass && stateObjOrHass.entity_id) return stateObjOrHass.entity_id;
  return undefined;
}

function zeptrionScenesSupported(stateObjOrHass, context) {
  const entityId = zeptrionSceneEntityId(stateObjOrHass, context);
  if (!entityId) return false;
  const domain = entityId.split('.')[0];
  if (domain !== 'cover' && domain !== 'light') return false;
  const entities = stateObjOrHass && stateObjOrHass.entities;
  if (entities && entities[entityId]) {
    return entities[entityId].platform === 'zeptrion_air';
  }
  return true; // older frontends: no entity registry here
}

class ZeptrionAirScenesFeature extends HTMLElement {
  static getStubConfig() {
    return { type: 'custom:zeptrion-air-scenes' };
  }

  setConfig(config) {
    if (!config) throw new Error('Invalid configuration');
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._update();
  }

  // Since Home Assistant 2025.x features get a context with the entity ID.
  set context(context) {
    this._context = context;
    this._render();
  }

  // Older Home Assistant versions pass the state object instead.
  set stateObj(stateObj) {
    this._stateObj = stateObj;
    this._render();
  }

  get _entityId() {
    return (this._context && this._context.entity_id) || (this._stateObj && this._stateObj.entity_id);
  }

  _render() {
    const entityId = this._entityId;
    if (!this._config || !entityId) return;
    if (this._renderedFor === entityId) return;
    this._renderedFor = entityId;
    if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        .row { display: flex; gap: 8px; height: var(--feature-height, 42px); }
        button {
          flex: 1 1 0;
          min-width: 0;
          border: none;
          border-radius: var(--feature-border-radius, 12px);
          background: var(--tile-color, var(--primary-color));
          background: color-mix(in srgb, var(--tile-color, var(--primary-color)) 20%, transparent);
          color: var(--primary-text-color);
          font: inherit;
          font-weight: 500;
          cursor: pointer;
        }
        button:hover { background: color-mix(in srgb, var(--tile-color, var(--primary-color)) 35%, transparent); }
        button:disabled { opacity: 0.5; cursor: default; }
      </style>
      <div class="row">
        ${ZEPTRION_SCENES.map(
          (n) => `<button type="button" data-scene="${n}" title="Scene S${n}" aria-label="Scene S${n}">S${n}</button>`
        ).join('')}
      </div>`;
    this.shadowRoot.querySelectorAll('button').forEach((button) => {
      button.addEventListener('click', (ev) => {
        ev.stopPropagation();
        this._recall(Number(button.dataset.scene));
      });
    });
    this._update();
  }

  _update() {
    if (!this.shadowRoot || !this._hass) return;
    const state = this._hass.states[this._entityId];
    const unavailable = !state || state.state === 'unavailable';
    this.shadowRoot.querySelectorAll('button').forEach((button) => {
      button.disabled = unavailable;
    });
  }

  _recall(scene) {
    const entityId = this._entityId;
    if (!this._hass || !entityId) return;
    zeptrionRecallScene(this._hass, entityId, scene);
  }
}

if (!customElements.get('zeptrion-air-scenes')) {
  customElements.define('zeptrion-air-scenes', ZeptrionAirScenesFeature);
  window.customCardFeatures = window.customCardFeatures || [];
  window.customCardFeatures.push({
    type: 'zeptrion-air-scenes',
    name: 'Zeptrion scenes S1–S4',
    supported: zeptrionScenesSupported,
    configurable: false,
  });
}

// ---------------------------------------------------------------------------
// Dashboard strategy "Zeptrion Air": builds a dashboard from all Zeptrion Air
// blinds and lights, one view per floor, one section per area.
//
//   strategy:
//     type: custom:zeptrion-air
//     scenes: true        # scene buttons S1–S4 on every tile (default true)
//
// New zApps appear on their own: the dashboard is generated on every load.
// ---------------------------------------------------------------------------

const ZEPTRION_COVER_OPEN_CLOSE = 1 | 2; // OPEN | CLOSE

// Texts of the generated dashboard, by the user's language (English otherwise).
const ZEPTRION_DASHBOARD_TEXTS = {
  en: { other: 'Other', empty: 'No Zeptrion Air blinds or lights found.' },
  de: { other: 'Weitere', empty: 'Keine Zeptrion-Air-Storen oder -Lichter gefunden.' },
  fr: { other: 'Autres', empty: 'Aucun store ni aucune lumière Zeptrion Air trouvé.' },
  it: { other: 'Altri', empty: 'Nessuna tenda o luce Zeptrion Air trovata.' },
};

function zeptrionDashboardText(hass, key) {
  const language = String((hass.locale && hass.locale.language) || hass.language || 'en').split('-')[0];
  return (ZEPTRION_DASHBOARD_TEXTS[language] || ZEPTRION_DASHBOARD_TEXTS.en)[key];
}
const ZEPTRION_COVER_TILT = 16 | 32; // OPEN_TILT | CLOSE_TILT

function zeptrionDashboardEntities(hass) {
  return Object.values(hass.entities || {})
    .filter((entry) => entry.platform === 'zeptrion_air' && !entry.hidden && !entry.entity_category)
    .filter((entry) => entry.entity_id.startsWith('cover.') || entry.entity_id.startsWith('light.'))
    .filter((entry) => entry.translation_key !== 'smartfront_led')
    .filter((entry) => hass.states[entry.entity_id]);
}

function zeptrionTile(hass, entityId, scenes) {
  const state = hass.states[entityId];
  const features = [];
  if (entityId.startsWith('cover.')) {
    const supported = (state && state.attributes.supported_features) || 0;
    if (supported & ZEPTRION_COVER_OPEN_CLOSE) features.push({ type: 'cover-open-close' });
    if (supported & ZEPTRION_COVER_TILT) features.push({ type: 'cover-tilt' });
  } else {
    const modes = (state && state.attributes.supported_color_modes) || [];
    if (modes.some((mode) => mode !== 'onoff')) features.push({ type: 'light-brightness' });
  }
  if (scenes) features.push({ type: 'custom:zeptrion-air-scenes' });
  return { type: 'tile', entity: entityId, features, features_position: 'bottom' };
}

function zeptrionByName(hass) {
  const name = (entityId) => (hass.states[entityId] && hass.states[entityId].attributes.friendly_name) || entityId;
  return (a, b) => {
    // blinds first, then lights, each alphabetically
    const kind = (id) => (id.startsWith('cover.') ? 0 : 1);
    return kind(a) - kind(b) || name(a).localeCompare(name(b));
  };
}

class ZeptrionAirDashboardStrategy extends HTMLElement {
  static async generate(config, hass) {
    const scenes = !config || config.scenes !== false;
    const areas = hass.areas || {};
    const floors = hass.floors || {};
    const devices = hass.devices || {};
    const groups = new Map(); // area_id ('' = none) -> entity IDs
    for (const entry of zeptrionDashboardEntities(hass)) {
      const areaId = entry.area_id || (devices[entry.device_id] && devices[entry.device_id].area_id) || '';
      if (!groups.has(areaId)) groups.set(areaId, []);
      groups.get(areaId).push(entry.entity_id);
    }
    if (!groups.size) {
      return {
        title: 'Zeptrion Air',
        views: [{ title: 'Zeptrion Air', cards: [{ type: 'markdown', content: zeptrionDashboardText(hass, 'empty') }] }],
      };
    }

    const sort = zeptrionByName(hass);
    const section = (areaId) => {
      const area = areas[areaId];
      return {
        type: 'grid',
        cards: [
          { type: 'heading', heading: area ? area.name : zeptrionDashboardText(hass, 'other'), icon: area && area.icon ? area.icon : undefined },
          ...groups.get(areaId).sort(sort).map((entityId) => zeptrionTile(hass, entityId, scenes)),
        ],
      };
    };

    // One view per floor (by level), areas without floor and entities without area last.
    const byFloor = new Map();
    for (const areaId of groups.keys()) {
      const floorId = (areas[areaId] && areas[areaId].floor_id) || '';
      if (!byFloor.has(floorId)) byFloor.set(floorId, []);
      byFloor.get(floorId).push(areaId);
    }
    const floorIds = [...byFloor.keys()].sort((a, b) => {
      if (!a) return 1;
      if (!b) return -1;
      const la = floors[a] && floors[a].level != null ? floors[a].level : 0;
      const lb = floors[b] && floors[b].level != null ? floors[b].level : 0;
      return lb - la || String(a).localeCompare(String(b));
    });
    const areaName = (id) => (areas[id] ? areas[id].name : '￿');
    const views = floorIds.map((floorId) => {
      const floor = floors[floorId];
      const title = floor ? floor.name : floorIds.length > 1 ? zeptrionDashboardText(hass, 'other') : 'Zeptrion Air';
      return {
        title,
        path: floor ? `floor-${floorId}` : 'other',
        icon: floor && floor.icon ? floor.icon : undefined,
        type: 'sections',
        max_columns: 4,
        sections: byFloor.get(floorId).sort((a, b) => areaName(a).localeCompare(areaName(b))).map(section),
      };
    });
    return { title: 'Zeptrion Air', views };
  }
}

if (!customElements.get('ll-strategy-dashboard-zeptrion-air')) {
  customElements.define('ll-strategy-dashboard-zeptrion-air', ZeptrionAirDashboardStrategy);
  window.customStrategies = window.customStrategies || [];
  window.customStrategies.push({
    type: 'zeptrion-air',
    strategyType: 'dashboard',
    name: 'Zeptrion Air',
    description: 'All Zeptrion Air blinds and lights, one view per floor, one section per area.',
  });
}
