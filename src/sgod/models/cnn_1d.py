"""Small causal CNN for last-frame classification of CAN windows."""
import torch
from torch import nn
from torch.nn import functional as F


class CausalConv1d(nn.Module):
    def __init__(self, in_channels, out_channels, kernel_size, dilation=1):
        super().__init__()
        self.left_padding = (kernel_size - 1) * dilation
        self.conv = nn.Conv1d(in_channels, out_channels, kernel_size, dilation=dilation)

    def forward(self, x):
        return self.conv(F.pad(x, (self.left_padding, 0)))


class CANConv1D(nn.Module):
    """Accept [batch, time, features]; return five unnormalized class logits."""
    def __init__(self, feature_count=24, window_size=64, class_count=5):
        super().__init__()
        self.config = dict(feature_count=feature_count, window_size=window_size,
                           class_count=class_count)
        self.encoder = nn.Sequential(
            CausalConv1d(feature_count, 32, 5), nn.ReLU(),
            CausalConv1d(32, 64, 3, dilation=2), nn.ReLU(),
            CausalConv1d(64, 64, 3, dilation=4), nn.ReLU())
        # Keep the last frame: its label is the target. Pool past context separately.
        self.head = nn.Sequential(nn.Linear(128 + feature_count, 64), nn.ReLU(),
                                  nn.Linear(64, class_count))

    def forward(self, x):
        if x.ndim != 3 or tuple(x.shape[1:]) != (
                self.config["window_size"], self.config["feature_count"]):
            raise ValueError("Expected [batch, window_size, feature_count]")
        encoded = self.encoder(x.transpose(1, 2))
        return self.head(torch.cat((encoded[:, :, -1], encoded.mean(dim=2),
                                    x[:, -1, :]), dim=1))
