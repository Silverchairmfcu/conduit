//! The first run's local harness step: the model endpoint (anything
//! OpenAI-compatible), its key and the model name. On Connect the app starts
//! its bundled harness shim (`harness_child`) and saves it as the Hermes
//! API-server connection, with Hermes chosen as the backend
//! (`onboarding: true`); the session then routes to chat. The shim, the
//! tools, approvals and skills need nothing from the user.

use std::path::PathBuf;
use std::rc::Rc;

use conduit_components::views::kit::Button;
use conduit_protocol::{HermesSettingsEdit, methods};
use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::prelude::*;
use gpui_kit::{
    AnyElement, App, AsyncWindowContext, ClickEvent, Context, Entity, EventEmitter, Role,
    SharedString, Subscription, WeakEntity, Window, div, px,
};

use crate::harness_child::{self, LocalModel};
use crate::l10n::{ActiveL10n as _, L10n};
use crate::stores::Stores;
use crate::views::forms::{self, field, form_buttons, form_error, form_group, normalize_url};
use crate::views::words;

#[derive(Clone, Debug, PartialEq)]
pub enum HarnessEvent {
    /// "Cancel": back to the chooser.
    Back,
}

pub struct HarnessView {
    stores: Stores,
    pub onboarding: bool,
    pub base_url: Entity<InputState>,
    pub api_key: Entity<InputState>,
    pub model: Entity<InputState>,
    pub busy: bool,
    pub error: Option<String>,
    _subscriptions: Vec<Subscription>,
}

impl EventEmitter<HarnessEvent> for HarnessView {}

impl HarnessView {
    pub fn new(
        stores: Stores,
        onboarding: bool,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Self {
        let l10n = cx.l10n().clone();
        let base_url = forms::input("https://example.com/v1", false, window, cx);
        let api_key = forms::input(l10n.desktop_api_key(), true, window, cx);
        let model = forms::input(l10n.desktop_local_harness_model(), false, window, cx);
        let subscriptions = vec![cx.subscribe_in(
            &model,
            window,
            |this: &mut Self, _, e: &InputEvent, window, cx| match e {
                InputEvent::PressEnter { .. } if this.can_connect(cx) => this.connect(window, cx),
                InputEvent::Change => cx.notify(),
                _ => {}
            },
        )];
        Self {
            stores,
            onboarding,
            base_url,
            api_key,
            model,
            busy: false,
            error: None,
            _subscriptions: subscriptions,
        }
    }

    fn can_connect(&self, cx: &App) -> bool {
        !self.busy
            && normalize_url(&forms::text(&self.base_url, cx)).is_some()
            && !forms::text(&self.model, cx).is_empty()
    }

    fn home_dir() -> PathBuf {
        std::env::var_os("HOME")
            .or_else(|| std::env::var_os("USERPROFILE"))
            .map(PathBuf::from)
            .unwrap_or_else(std::env::temp_dir)
    }

    /// Starts the bundled shim and saves it as the Hermes API-server
    /// connection (chosen as the backend when this is the first run).
    pub fn connect(&mut self, _window: &mut Window, cx: &mut Context<Self>) {
        if self.busy {
            return;
        }
        let l10n = cx.l10n().clone();
        let raw_endpoint = forms::text(&self.base_url, cx);
        let model = forms::text(&self.model, cx);
        if model.is_empty() {
            self.error = Some(l10n.desktop_local_harness_missing());
            cx.notify();
            return;
        }
        let Some(base_url) = normalize_url(&raw_endpoint) else {
            self.error = Some(l10n.desktop_invalid_server_address());
            cx.notify();
            return;
        };
        let local = LocalModel {
            base_url,
            api_key: forms::raw(&self.api_key, cx),
            model,
        };
        let running = match harness_child::start(&local, &Self::home_dir()) {
            Ok(r) => r,
            Err(e) => {
                log::warn!("local harness did not start: {e}");
                self.error = Some(l10n.desktop_local_harness_start_failed());
                cx.notify();
                return;
            }
        };
        let edit = HermesSettingsEdit {
            enabled: true,
            base_url: running.url,
            mode: "responses".into(),
            api_key: Some(running.key),
            session_key: None,
            desktop_profile: "default".into(),
            desktop_auth_kind: "legacyToken".into(),
            legacy_token: None,
            allow_self_signed_certificates: false,
            tailscale_routing: "auto".into(),
            onboarding: self.onboarding,
            allow_plain_http: true,
        };
        let call = self
            .stores
            .connection
            .read(cx)
            .rpc()
            .call::<methods::HermesSaveSettings>(&edit);
        self.busy = true;
        self.error = None;
        cx.notify();
        let session = self.stores.session.clone();
        cx.spawn_in(
            _window,
            async move |this: WeakEntity<Self>, cx: &mut AsyncWindowContext| {
                let result = call.await;
                session.update(cx, |s, cx| s.refresh(cx));
                let _ = this.update_in(cx, |s, _window, cx| {
                    s.busy = false;
                    if let Err(e) = result {
                        log::warn!("hermes.settings.saveSettings (local harness): {e}");
                        s.error = Some(words::connect_error(&e, &l10n));
                    }
                    cx.notify();
                });
            },
        )
        .detach();
    }
}

impl Render for HarnessView {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let l10n = cx.l10n().clone();
        let this = cx.entity().downgrade();
        let act = |f: fn(&mut HarnessView, &mut Window, &mut Context<HarnessView>)| {
            let this = this.clone();
            Rc::new(move |_: &ClickEvent, window: &mut Window, cx: &mut App| {
                let _ = this.update(cx, |s, cx| f(s, window, cx));
            })
        };
        let back = {
            let this = this.clone();
            Rc::new(move |_: &ClickEvent, _: &mut Window, cx: &mut App| {
                let _ = this.update(cx, |s, cx| {
                    s.error = None;
                    cx.emit(HarnessEvent::Back);
                    cx.notify();
                });
            })
        };
        let fields = vec![
            field(
                l10n.desktop_server_address(),
                &self.base_url,
                None,
                None,
                window,
                cx,
            )
            .into_any_element(),
            field(
                l10n.desktop_api_key(),
                &self.api_key,
                None,
                None,
                window,
                cx,
            )
            .into_any_element(),
            field(
                l10n.desktop_local_harness_model(),
                &self.model,
                None,
                None,
                window,
                cx,
            )
            .into_any_element(),
        ];
        div()
            .id("harness-form")
            .role(Role::Form)
            .aria_label(l10n.desktop_local_harness())
            .flex()
            .flex_col()
            .gap(px(14.))
            .child(form_group(fields, cx))
            .when_some(self.error.clone(), |d, e| {
                d.child(form_error("harness-setup-error", e, cx))
            })
            .child(form_buttons(vec![
                Button::new("harness-back", l10n.cancel())
                    .on_click(back)
                    .into_any_element(),
                Button::new(
                    "harness-connect",
                    if self.busy {
                        l10n.desktop_connecting()
                    } else {
                        l10n.desktop_connect()
                    },
                )
                .primary()
                .disabled(!self.can_connect(cx))
                .on_click(act(|s, w, cx| s.connect(w, cx)))
                .into_any_element(),
            ]))
    }
}

/// Shared text used by the onboarding panel for this step.
pub fn title(l: &L10n) -> String {
    l.desktop_local_harness()
}

/// The subtitle under the step's title (shared strings).
pub fn subtitle(l: &L10n) -> String {
    l.desktop_local_harness_subtitle()
}

#[allow(dead_code)]
fn _shared(s: SharedString) -> AnyElement {
    div().child(s).into_any_element()
}
