import pcbnew
import webbrowser
import wx

from .push_thread import *
from .result_event import *


class PushToStatusForm(wx.Frame):
    WIDTH = 300

    def __init__(self):
        wx.Dialog.__init__(
            self,
            None,
            id=wx.ID_ANY,
            title="AISLER Push",
            pos=wx.DefaultPosition,
            size=wx.DefaultSize,
            style=wx.DEFAULT_DIALOG_STYLE,
        )

        self.SetSizeHints(wx.DefaultSize, wx.DefaultSize)

        self.m_sizer = wx.BoxSizer(wx.VERTICAL)

        self.m_gaugeStatus = wx.Gauge(
            self,
            wx.ID_ANY,
            100,
            wx.DefaultPosition,
            wx.Size(PushToStatusForm.WIDTH, 10),
            wx.GA_HORIZONTAL,
        )
        self.m_gaugeStatus.SetValue(0)
        self.m_sizer.Add(self.m_gaugeStatus, 0, wx.ALL, 10)
        self.m_textStatus = wx.StaticText(
            self, wx.ID_ANY, "Generating manufacturing assets..."
        )
        self.m_textStatus.Wrap(PushToStatusForm.WIDTH)
        self.m_sizer.Add(self.m_textStatus, 0, wx.ALL, 10)

        # Shown while waiting for the user to confirm the sign-in code in the browser
        self.link = None
        self.m_buttonLink = wx.Button(self, wx.ID_ANY, "Open AISLER again")
        self.m_buttonLink.Bind(wx.EVT_BUTTON, self.openLink)
        self.m_buttonLink.Hide()
        self.m_sizer.Add(self.m_buttonLink, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.ALIGN_CENTER_HORIZONTAL, 10)

        self.SetSizer(self.m_sizer)
        self.Layout()
        self.m_sizer.Fit(self)

        self.Centre(wx.BOTH)

        EVT_RESULT(self, self.updateDisplay)
        self.thread = PushThread(self)
        self.Bind(wx.EVT_CLOSE, self.onClose)

    def onClose(self, event):
        # Stop the push, e.g. if the user does not want to sign in
        self.thread.cancel()
        event.Skip()

    def updateDisplay(self, status):
        if status.progress == 100:
            pcbnew.Refresh()
            self.Destroy()
        if status.progress != -1:
            self.m_gaugeStatus.SetValue(status.progress)
        link = getattr(status, 'link', None)
        if link != self.link:
            self.link = link
            self.m_buttonLink.Show(link is not None)
            self.m_sizer.Fit(self)
        if status.message != None:
            self.m_textStatus.SetLabel(status.message)
            # wxWidgets 3.3 skips wrapping again with an unchanged width, even for a new label
            self.m_textStatus.Wrap(-1)
            self.m_textStatus.Wrap(PushToStatusForm.WIDTH)
            self.m_sizer.Fit(self)

    def openLink(self, event):
        if self.link:
            webbrowser.open(self.link)


class PushForKiCadPlugin(pcbnew.ActionPlugin):
    def __init__(self):
        self.name = "Push layout to AISLER"
        self.category = "Manufacturing"
        self.pcbnew_icon_support = hasattr(self, "show_toolbar_button")
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(os.path.dirname(__file__), "ui_icon.png")
        self.dark_icon_file_name = os.path.join(
            os.path.dirname(__file__), "ui_icon.png"
        )
        self.description = "Push current layout to AISLER"

    def Run(self):
        PushToStatusForm().Show()
