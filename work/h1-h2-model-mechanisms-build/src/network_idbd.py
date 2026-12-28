"""Faithful Sutton (1992) ScalarNetworkIDBD, Dohare et al. (2024) Continual Backprop,
MemoryGatingHead (Trial A), and experimental NormalizedMetaStepLoRAOptimizer (Trial B).

Honest Attribution Notice:
- Oak Lab's archived July 2026 exposition (`references/papers/networkidbd-oaklab-2026-11-29.html`)
  describes the linear 4,096-feature and NoisyMNIST problems qualitatively but does not publish
  exact equations or source code.
- `ScalarNetworkIDBD` faithfully implements Sutton (1992) IDBD extended to nonlinear networks
  (separating scalar residual error delta = y - y_hat from exact sensitivity phi_p = d y_hat / d w_p,
  using Sutton's exact sign-preserving trace decay `h * max(1 - s * alpha * phi^2, 0) + s * alpha * delta * phi`)
  augmented with explicit self-contained numerical stabilizers (scale-free peak/EMA meta-gradient
  normalizer v_p, activity-gated log-step-size decay, and overshoot bound s = min(1, eta / sum alpha phi^2)).
- `ContinualBackpropHook` implements Dohare et al. (Nature 2024, Algorithm 1).
- `NormalizedMetaStepLoRAOptimizer` is an explicitly labeled experimental project-authored
  cross-entropy LoRA extension (NOT verbatim Oak Lab scalar NetworkIDBD).
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import torch
import torch.nn as nn


class ScalarNetworkIDBD:
    """Faithful Sutton (1992) scalar-error IDBD extended to arbitrary scalar-output PyTorch networks."""

    def __init__(
        self,
        params: Iterable[nn.Parameter],
        alpha_init: float = 1e-6,
        theta: float = 0.05,
        tau: float = 100.0,
        decay_eps: float = 0.9995,
        overshoot_eta: float = 0.5,
        alpha_min: float = 1e-10,
        alpha_max: float = 1.0,
    ) -> None:
        self.params: list[nn.Parameter] = [p for p in params if p.requires_grad]
        self.alpha_init = float(alpha_init)
        self.theta = float(theta)
        self.tau = float(tau)
        self.decay_log = math.log(float(decay_eps)) if decay_eps < 1.0 else 0.0
        self.overshoot_eta = float(overshoot_eta)
        self.beta_min = math.log(float(alpha_min))
        self.beta_max = math.log(float(alpha_max))
        self.beta_init = math.log(float(alpha_init))

        self.beta: list[torch.Tensor] = [
            torch.full_like(p.data, self.beta_init, dtype=torch.float32) for p in self.params
        ]
        self.h: list[torch.Tensor] = [
            torch.zeros_like(p.data, dtype=torch.float32) for p in self.params
        ]
        self.v: list[torch.Tensor] = [
            torch.zeros_like(p.data, dtype=torch.float32) for p in self.params
        ]
        self.step_count: int = 0

    def state_bytes(self) -> int:
        return sum(t.numel() * t.element_size() for lst in (self.beta, self.h, self.v) for t in lst)

    def get_alpha(self, param_idx: int) -> torch.Tensor:
        return torch.exp(self.beta[param_idx])

    def reset_unit_slice(
        self,
        in_param_idx: int,
        out_param_idx: int,
        unit_idx: int,
        in_bias_idx: int | None = None,
    ) -> None:
        """Reset IDBD optimizer state for a single reinitialized hidden unit (for CBP integration)."""
        self.beta[in_param_idx][unit_idx].fill_(self.beta_init)
        self.h[in_param_idx][unit_idx].zero_()
        self.v[in_param_idx][unit_idx].zero_()
        if in_bias_idx is not None:
            self.beta[in_bias_idx][unit_idx].fill_(self.beta_init)
            self.h[in_bias_idx][unit_idx].zero_()
            self.v[in_bias_idx][unit_idx].zero_()
        self.beta[out_param_idx][:, unit_idx].fill_(self.beta_init)
        self.h[out_param_idx][:, unit_idx].zero_()
        self.v[out_param_idx][:, unit_idx].zero_()

    def step(self, y_hat: torch.Tensor, target: torch.Tensor | float) -> float:
        """Perform one online scalar-error NetworkIDBD update.

        Args:
            y_hat: scalar prediction tensor with grad_fn attached (shape () or (1,) or (1, 1)).
            target: scalar target value.
        Returns:
            float residual error delta = target - y_hat.
        """
        y_scalar = y_hat.reshape(())
        t_val = (
            target.reshape(()).to(device=y_scalar.device, dtype=torch.float32)
            if isinstance(target, torch.Tensor)
            else torch.tensor(float(target), device=y_scalar.device, dtype=torch.float32)
        )
        delta = (t_val - y_scalar.detach().float()).item()

        # Exact prediction sensitivities phi_p = d(y_hat)/d(w_p)
        phis = torch.autograd.grad(y_scalar, self.params, retain_graph=False, allow_unused=True)

        with torch.no_grad():
            # Pass 1: update normalizer v_p, log step-size beta_p, and compute overshoot sum S
            alphas: list[torch.Tensor | None] = []
            phi_sq_list: list[torch.Tensor | None] = []
            total_curvature = 0.0

            for idx, (p, phi_raw) in enumerate(zip(self.params, phis)):
                if phi_raw is None:
                    alphas.append(None)
                    phi_sq_list.append(None)
                    continue
                phi = phi_raw.float()
                phi_sq = phi * phi
                alpha_old = torch.exp(self.beta[idx])

                # Meta-gradient g_meta = delta * phi * h
                g_meta = (delta * phi) * self.h[idx]
                abs_g = g_meta.abs()

                # Scale-free peak/EMA normalizer v_p
                ema_rate = torch.clamp((alpha_old * phi_sq) / self.tau, max=1.0)
                v_ema = self.v[idx] + ema_rate * (abs_g - self.v[idx])
                self.v[idx] = torch.maximum(abs_g, v_ema)

                # Activity-gated log-step-size update
                active_mask = (phi != 0).float()
                norm_meta = g_meta / torch.clamp(self.v[idx], min=1e-30)
                self.beta[idx] = torch.clamp(
                    self.beta[idx] + self.theta * norm_meta + self.decay_log * active_mask,
                    min=self.beta_min,
                    max=self.beta_max,
                )
                alpha = torch.exp(self.beta[idx])
                alphas.append(alpha)
                phi_sq_list.append(phi_sq)
                total_curvature += float((alpha * phi_sq).sum().item())

            # Overshoot bound s = min(1.0, eta / sum_p alpha_p phi_p^2)
            s = min(1.0, self.overshoot_eta / max(total_curvature, 1e-30)) if total_curvature > 0.0 else 1.0

            # Pass 2: weight update + Sutton (1992) sign-preserving trace update
            for idx, (p, phi_raw, alpha, phi_sq) in enumerate(
                zip(self.params, phis, alphas, phi_sq_list)
            ):
                if phi_raw is None or alpha is None or phi_sq is None:
                    continue
                phi = phi_raw.float()
                step_vec = (s * delta) * (alpha * phi)
                p.data.add_(step_vec.to(dtype=p.data.dtype))
                # Exact Sutton (1992) sign-preserving clamp on decay factor ONLY:
                # h <- h * max(1 - s * alpha * phi^2, 0) + s * alpha * delta * phi
                decay = torch.clamp(1.0 - s * alpha * phi_sq, min=0.0)
                self.h[idx].mul_(decay).add_(step_vec)

        self.step_count += 1
        return delta


class ContinualBackpropHook:
    """Dohare et al. (Nature 2024, Algorithm 1) selective unit reinitialization for 2-layer ReLU MLP."""

    def __init__(
        self,
        in_layer: nn.Linear,
        out_layer: nn.Linear,
        decay: float = 0.99,
        maturity_threshold: int = 100,
        replacement_rate: float = 1e-3,
        init_bound: float | None = None,
    ) -> None:
        self.in_layer = in_layer
        self.out_layer = out_layer
        self.decay = float(decay)
        self.maturity_threshold = int(maturity_threshold)
        self.replacement_rate = float(replacement_rate)
        self.init_bound = init_bound
        n_hidden = in_layer.out_features
        dev = in_layer.weight.device
        self.age = torch.zeros(n_hidden, device=dev, dtype=torch.long)
        self.utility = torch.zeros(n_hidden, device=dev, dtype=torch.float32)
        self.units_to_replace: float = 0.0
        self.total_reinitialized: int = 0

    @torch.no_grad()
    def update_and_reinit(
        self,
        hidden_act: torch.Tensor,
        idbd_opt: ScalarNetworkIDBD | None = None,
        in_w_idx: int = 0,
        out_w_idx: int = 2,
        in_b_idx: int | None = 1,
    ) -> int:
        """Update EMA contribution utility verbatim per Dohare et al. (Nature 2024, Eq. 1 & Alg. 1):
            u_l[i] <- eta * u_l[i] + (1 - eta) * |h_l[i]| * sum_k |w_{l+1}[k, i]|
        and selectively reinitialize mature lowest-utility hidden units.
        """
        h = hidden_act.detach().float().reshape(-1, self.in_layer.out_features).mean(dim=0)
        self.age += 1

        # Verbatim Dohare et al. (Nature 2024) Eq. 1 contribution utility: |h_i| * sum_k |w_out[k, i]|
        out_mag = self.out_layer.weight.detach().float().abs().sum(dim=0)
        inst_util = h.abs() * out_mag
        self.utility.mul_(self.decay).add_(inst_util, alpha=1.0 - self.decay)

        eligible = self.age > self.maturity_threshold
        n_eligible = int(eligible.sum().item())
        if n_eligible == 0:
            return 0

        self.units_to_replace += n_eligible * self.replacement_rate
        replaced = 0
        while self.units_to_replace >= 1.0:
            eligible_idx = torch.nonzero(self.age > self.maturity_threshold, as_tuple=False).squeeze(-1)
            if eligible_idx.numel() == 0:
                break
            worst_pos = int(torch.argmin(self.utility[eligible_idx]).item())
            r = int(eligible_idx[worst_pos].item())

            # Resample incoming weights, zero outgoing weights
            bound = (
                self.init_bound
                if self.init_bound is not None
                else math.sqrt(6.0 / self.in_layer.in_features)
            )
            self.in_layer.weight.data[r].uniform_(-bound, bound)
            if self.in_layer.bias is not None:
                self.in_layer.bias.data[r].zero_()
            self.out_layer.weight.data[:, r].zero_()

            self.age[r] = 0
            self.utility[r] = 0.0
            if idbd_opt is not None:
                idbd_opt.reset_unit_slice(in_w_idx, out_w_idx, r, in_bias_idx=in_b_idx)

            self.units_to_replace -= 1.0
            self.total_reinitialized += 1
            replaced += 1

        return replaced


class MemoryGatingHead(nn.Module):
    """Trial A lightweight 2-layer ReLU memory utility/gating predictor (256 -> 512 -> 1)."""

    def __init__(
        self,
        in_dim: int = 256,
        hidden_dim: int = 512,
        in_init_bound: float = 0.01,
        zero_out: bool = True,
    ) -> None:
        super().__init__()
        self.fc1 = nn.Linear(in_dim, hidden_dim, bias=True)
        self.fc2 = nn.Linear(hidden_dim, 1, bias=False)
        nn.init.uniform_(self.fc1.weight, -in_init_bound, in_init_bound)
        nn.init.zeros_(self.fc1.bias)
        if zero_out:
            nn.init.zeros_(self.fc2.weight)
        else:
            nn.init.uniform_(self.fc2.weight, -0.01, 0.01)
        self.last_hidden: torch.Tensor | None = None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = torch.relu(self.fc1(x))
        self.last_hidden = h
        return self.fc2(h).squeeze(-1)


class NormalizedMetaStepLoRAOptimizer(torch.optim.Optimizer):
    """EXPERIMENTAL project-authored cross-entropy LoRA meta-step-size optimizer (Trial B).

    Explicitly NOT verbatim Oak Lab scalar NetworkIDBD: adapts normalized IDBD-style
    per-parameter log step-sizes to multi-token cross-entropy gradients g_t = grad_w l_t:
      - m_t = -g_t * h_t
      - v_t = max(|m_t|, 0.95 * v_{t-1} + 0.05 * |m_t|)
      - beta_{t+1} = clip(beta_t + theta * m_t / (v_t + 1e-12) - decay, ln(alpha_min), ln(alpha_max))
      - alpha_{t+1} = exp(beta_{t+1})
      - w_{t+1} = w_t - alpha_{t+1} * g_t
      - h_{t+1} = h_t * clip(1 - alpha_{t+1} * g_hat_sq, 0.0, 0.99) - alpha_{t+1} * g_t
        where g_hat_sq = g_t^2 / (mean(g_t^2) + 1e-12)
    """

    def __init__(
        self,
        params: Iterable[nn.Parameter],
        alpha_init: float = 2e-4,
        theta: float = 0.05,
        decay: float = 5e-4,
        alpha_min: float = 1e-6,
        alpha_max: float = 3e-3,
        max_grad_norm: float | None = 1.0,
    ) -> None:
        defaults = dict(
            alpha_init=float(alpha_init),
            theta=float(theta),
            decay=float(decay),
            beta_min=math.log(float(alpha_min)),
            beta_max=math.log(float(alpha_max)),
            beta_init=math.log(float(alpha_init)),
            max_grad_norm=max_grad_norm,
        )
        super().__init__(params, defaults)

    def reset_lora_channel(self, param: nn.Parameter, dim: int, idx: int) -> None:
        st = self.state.get(param)
        if not st:
            return
        beta_init = self.param_groups[0]["beta_init"]
        if dim == 0:
            st["beta"][idx].fill_(beta_init)
            st["h"][idx].zero_()
            st["v"][idx].zero_()
        else:
            st["beta"][:, idx].fill_(beta_init)
            st["h"][:, idx].zero_()
            st["v"][:, idx].zero_()

    @torch.no_grad()
    def step(self, closure=None):
        loss = None
        if closure is not None:
            with torch.enable_grad():
                loss = closure()

        for group in self.param_groups:
            theta = group["theta"]
            decay = group["decay"]
            beta_min = group["beta_min"]
            beta_max = group["beta_max"]
            beta_init = group["beta_init"]
            max_norm = group["max_grad_norm"]

            if max_norm is not None:
                torch.nn.utils.clip_grad_norm_(
                    [p for p in group["params"] if p.grad is not None], max_norm
                )

            for p in group["params"]:
                if p.grad is None:
                    continue
                g = p.grad.float()
                st = self.state[p]
                if len(st) == 0:
                    st["beta"] = torch.full_like(p.data, beta_init, dtype=torch.float32)
                    st["h"] = torch.zeros_like(p.data, dtype=torch.float32)
                    st["v"] = torch.zeros_like(p.data, dtype=torch.float32)

                beta = st["beta"]
                h = st["h"]
                v = st["v"]

                m = -g * h
                abs_m = m.abs()
                v.copy_(torch.maximum(abs_m, 0.95 * v + 0.05 * abs_m))

                beta.add_(theta * (m / (v + 1e-12)) - decay)
                beta.clamp_(min=beta_min, max=beta_max)
                alpha = torch.exp(beta)

                p.data.add_((-alpha * g).to(dtype=p.data.dtype))

                g_sq = g * g
                g_hat_sq = g_sq / (g_sq.mean() + 1e-12)
                trace_decay = torch.clamp(1.0 - alpha * g_hat_sq, min=0.0, max=0.99)
                h.mul_(trace_decay).add_(-alpha * g)

        return loss

    def summary_stats(self) -> dict[str, float]:
        alphas = []
        for group in self.param_groups:
            for p in group["params"]:
                st = self.state.get(p)
                if st and "beta" in st:
                    alphas.append(torch.exp(st["beta"]).reshape(-1))
        if not alphas:
            return {"mean_alpha": 0.0, "min_alpha": 0.0, "max_alpha": 0.0}
        cat = torch.cat(alphas)
        return {
            "mean_alpha": float(cat.mean().item()),
            "min_alpha": float(cat.min().item()),
            "max_alpha": float(cat.max().item()),
            "p90_alpha": float(torch.quantile(cat, 0.9).item()),
            "p10_alpha": float(torch.quantile(cat, 0.1).item()),
        }


class LoRACBPRankRefreshHook:
    """Continual-backprop rank-channel refresher across PEFT LoRA (lora_A, lora_B) bottlenecks."""

    def __init__(
        self,
        model: nn.Module,
        decay: float = 0.95,
        maturity_threshold: int = 12,
        replacement_rate: float = 0.02,
    ) -> None:
        self.decay = float(decay)
        self.maturity_threshold = int(maturity_threshold)
        self.replacement_rate = float(replacement_rate)
        self.pairs: list[tuple[str, nn.Parameter, nn.Parameter]] = []
        for name, mod in model.named_modules():
            if hasattr(mod, "lora_A") and hasattr(mod, "lora_B"):
                if "default" in mod.lora_A and "default" in mod.lora_B:
                    wa = mod.lora_A["default"].weight  # (r, in_features)
                    wb = mod.lora_B["default"].weight  # (out_features, r)
                    self.pairs.append((name, wa, wb))
        self.age = [torch.zeros(wa.shape[0], device=wa.device, dtype=torch.long) for _, wa, _ in self.pairs]
        self.utility = [torch.zeros(wa.shape[0], device=wa.device, dtype=torch.float32) for _, wa, _ in self.pairs]
        self.counters = [0.0 for _ in self.pairs]
        self.total_reinitialized: int = 0

    @torch.no_grad()
    def step(self, meta_opt: NormalizedMetaStepLoRAOptimizer | None = None) -> int:
        replaced = 0
        for idx, (_name, wa, wb) in enumerate(self.pairs):
            self.age[idx] += 1
            # Bottleneck channel utility: ||lora_A[k,:]||_2 * ||lora_B[:,k]||_2
            u_inst = wa.detach().float().norm(dim=1) * wb.detach().float().norm(dim=0)
            self.utility[idx].mul_(self.decay).add_(u_inst, alpha=1.0 - self.decay)

            eligible = torch.nonzero(self.age[idx] > self.maturity_threshold, as_tuple=False).squeeze(-1)
            if eligible.numel() == 0:
                continue
            self.counters[idx] += eligible.numel() * self.replacement_rate
            while self.counters[idx] >= 1.0:
                eligible = torch.nonzero(self.age[idx] > self.maturity_threshold, as_tuple=False).squeeze(-1)
                if eligible.numel() == 0:
                    break
                k = int(eligible[int(torch.argmin(self.utility[idx][eligible]).item())].item())
                bound = 1.0 / math.sqrt(wa.shape[1])
                wa.data[k].uniform_(-bound, bound)
                wb.data[:, k].zero_()
                self.age[idx][k] = 0
                self.utility[idx][k] = 0.0
                if meta_opt is not None:
                    meta_opt.reset_lora_channel(wa, dim=0, idx=k)
                    meta_opt.reset_lora_channel(wb, dim=1, idx=k)
                self.counters[idx] -= 1.0
                self.total_reinitialized += 1
                replaced += 1
        return replaced
