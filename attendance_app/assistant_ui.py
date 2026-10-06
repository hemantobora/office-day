"""Native resizable assistant chat. Enter sends; Shift+Enter inserts a newline."""
import asyncio
import json
import re
import threading
import AppKit as A
import objc
from Foundation import NSObject, NSMutableAttributedString, NSAttributedString
from PyObjCTools import AppHelper
from .assistant import (configuration, credentials, SERVICE, save_configuration,
                        run_agent, apply_proposal)


def error_message(error):
    """Inspect wrapped provider errors without displaying bodies or credentials."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        status = getattr(error, 'status_code', None)
        if status == 429:
            return 'The provider rate limit was reached. Wait a moment, then try again. No changes were saved.'
        if status in (401, 403):
            return 'The provider rejected access. Check the API key and model permissions. No changes were saved.'
        if status is not None:
            return f'The provider returned HTTP {status}. Check the model and connection settings. No changes were saved.'
        if isinstance(error, TimeoutError):
            return 'The request timed out. Try a shorter request. No changes were saved.'
        last_type = type(error).__name__
        error = error.__cause__ or error.__context__
    return f'Request failed ({last_type}). Check the provider and MCP connections. No changes were saved.'


class MessageInputDelegate(NSObject):
    def textView_doCommandBySelector_(self, text_view, selector):
        command = (
            selector.decode()
            if isinstance(selector, bytes)
            else str(selector)
        )
        if command != 'insertNewline:':
            return False

        event = A.NSApp().currentEvent()
        if event and (
            event.modifierFlags() & A.NSEventModifierFlagShift
        ):
            return False  # Let AppKit insert a newline.

        self.chat_controller.send_(text_view)
        return True


def styled_message(role, text):
    """Render common Markdown as native attributed text, with no HTML or scripts."""
    output = NSMutableAttributedString.alloc().initWithString_('')
    def add(value, font, color=None):
        paragraph = A.NSMutableParagraphStyle.alloc().init()
        paragraph.setLineSpacing_(3)
        output.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(value, {
            A.NSFontAttributeName: font,
            A.NSForegroundColorAttributeName: color or A.NSColor.labelColor(),
            A.NSParagraphStyleAttributeName: paragraph,
        }))
    add(role.upper()+'\n', A.NSFont.boldSystemFontOfSize_(11), A.NSColor.secondaryLabelColor())
    code_block = False
    for line in str(text).splitlines():
        if line.strip().startswith('```'):
            code_block = not code_block
            continue
        if code_block:
            add(line+'\n', A.NSFont.monospacedSystemFontOfSize_weight_(12,A.NSFontWeightRegular))
            continue
        heading = re.match(r'^#{1,6}\s+(.*)', line)
        if heading:
            add(heading.group(1)+'\n', A.NSFont.boldSystemFontOfSize_(15))
            continue
        line = re.sub(r'^\s*[-*+]\s+', '  • ', line)
        # Preserve links as readable text and URL; no remote content is loaded.
        line = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1 (\2)', line)
        for part in re.split(r'(\*\*[^*]+\*\*|`[^`]+`)', line):
            if part.startswith('**') and part.endswith('**'):
                add(part[2:-2], A.NSFont.boldSystemFontOfSize_(13))
            elif part.startswith('`') and part.endswith('`'):
                add(part[1:-1], A.NSFont.monospacedSystemFontOfSize_weight_(12,A.NSFontWeightRegular))
            else:
                add(part,A.NSFont.systemFontOfSize_(13))
        add('\n',A.NSFont.systemFontOfSize_(13))
    add('\n',A.NSFont.systemFontOfSize_(13))
    return output


class AssistantController(NSObject):
    @objc.python_method
    def setup(self, owner):
        from .ui import button, label
        self.owner=owner;self.history=[];self.proposal=[];self.busy=False
        style=(A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable |
               A.NSWindowStyleMaskMiniaturizable | A.NSWindowStyleMaskResizable)
        self.window=A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(((0,0),(820,700)),style,A.NSBackingStoreBuffered,False)
        self.window.setTitle_('Office Day Assistant');self.window.setReleasedWhenClosed_(False)
        self.window.setContentMinSize_((780,650));self.window.setDelegate_(self)
        view=self.window.contentView()
        self.heading=label('Office Day Assistant',20,0,420,height=28,size=21)
        self.subtitle=label('Plan your days. Review changes before saving.',20,0,600,size=12)
        self.reset_button=button('New chat',0,0,100,self,'reset:')
        self.configure_button=button('Configure',0,0,100,self,'configure:')
        self.chat_scroll,self.transcript=self.make_text_scroll(False)
        self.review_title=label('No pending changes',20,0,500,size=12)
        self.review_scroll,self.review=self.make_text_scroll(False)
        self.apply=button('Review & apply',0,0,150,self,'apply:');self.apply.setEnabled_(False)
        self.input_scroll,self.input=self.make_text_scroll(True)
        self.input_delegate = MessageInputDelegate.alloc().init()
        self.input_delegate.chat_controller = self
        self.input.setDelegate_(self.input_delegate)
        self.send=button('Send',0,0,100,self,'send:')
        self.status=label('Ready · Enter sends · Shift+Enter adds a line',20,0,670,size=11)
        self.spinner=A.NSProgressIndicator.alloc().initWithFrame_(((0,0),(16,16)))
        self.spinner.setStyle_(A.NSProgressIndicatorStyleSpinning)
        self.spinner.setDisplayedWhenStopped_(False)
        for child in (self.heading,self.subtitle,self.reset_button,self.configure_button,
                      self.chat_scroll,self.review_title,self.review_scroll,self.apply,
                      self.input_scroll,self.send,self.status,self.spinner):view.addSubview_(child)
        self.append('Ask about attendance, explore a plan, or prepare date changes.', 'Office Day')
        self.layout();self.window.center()
        return self

    @objc.python_method
    def make_text_scroll(self, editable):
        scroll=A.NSScrollView.alloc().initWithFrame_(((0,0),(600,100)))
        scroll.setHasVerticalScroller_(True);scroll.setBorderType_(A.NSBezelBorder)
        text = A.NSTextView.alloc().initWithFrame_(
            ((0, 0), (600, 100))
        )
        text.setEditable_(editable);text.setSelectable_(True);text.setRichText_(False)
        text.setFont_(A.NSFont.systemFontOfSize_(13));text.setTextColor_(A.NSColor.labelColor())
        text.setBackgroundColor_(A.NSColor.textBackgroundColor())
        text.setTextContainerInset_((12,10));text.setVerticallyResizable_(True)
        text.setHorizontallyResizable_(False);text.setAutoresizingMask_(A.NSViewWidthSizable)
        text.textContainer().setWidthTracksTextView_(True)
        if editable:text.setAllowsUndo_(True)
        scroll.setDocumentView_(text)
        return scroll,text

    @objc.python_method
    def layout(self):
        frame=self.window.contentView().bounds();w,h=frame.size.width,frame.size.height
        def place(view,x,y,width,height):view.setFrame_(((x,y),(width,height)))
        place(self.heading,20,h-46,w-260,28);place(self.subtitle,20,h-70,w-40,22)
        place(self.reset_button,w-230,h-44,100,30);place(self.configure_button,w-120,h-44,100,30)
        place(self.chat_scroll,20,300,w-40,h-380)
        place(self.review_title,20,270,w-210,22);place(self.apply,w-170,263,150,30)
        place(self.review_scroll,20,154,w-40,105)
        place(self.input_scroll,20,52,w-150,86);place(self.send,w-120,80,100,32)
        place(self.status,20,20,w-70,22);place(self.spinner,w-40,24,16,16)

    def windowDidResize_(self, notification):
        self.layout()

    @objc.python_method
    def show(self):
        self.window.makeKeyAndOrderFront_(None);A.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeFirstResponder_(self.input)

    @objc.python_method
    def append(self, text, role='Office Day'):
        self.transcript.textStorage().appendAttributedString_(styled_message(role,text))
        # NSString length is UTF-16; Python len breaks ranges containing emoji.
        self.transcript.scrollRangeToVisible_((self.transcript.textStorage().length(),0))

    @objc.python_method
    def set_busy(self, busy):
        self.busy=busy;self.send.setEnabled_(not busy)
        self.reset_button.setEnabled_(not busy);self.configure_button.setEnabled_(not busy)
        self.apply.setEnabled_(not busy and bool(self.proposal))
        if busy:
            self.status.setStringValue_('Working…');self.spinner.startAnimation_(None)
        else:
            self.status.setStringValue_('Ready · Enter sends · Shift+Enter adds a line')
            self.spinner.stopAnimation_(None)

    def configure_(self,sender):
        if not self.busy:configure(self.owner)

    def reset_(self,sender):
        if self.busy:return
        self.history=[];self.proposal=[];self.apply.setEnabled_(False)
        self.transcript.setString_('');self.review.setString_('')
        self.review_title.setStringValue_('No pending changes')
        self.append('New chat.');self.window.makeFirstResponder_(self.input)

    def send_(self,sender):
        prompt=str(self.input.string()).strip()
        if self.busy or not prompt:return
        self.proposal=[];self.review.setString_('');self.review_title.setStringValue_('No pending changes')
        self.set_busy(True)
        try:
            self.input.setString_('');self.append(prompt,'You')
            threading.Thread(target=self.work,args=(prompt,),daemon=True).start()
        except Exception as error:
            self.set_busy(False);self.append(error_message(error),'Error')

    @objc.python_method
    def approve(self,name,args):
        event=threading.Event();answer=[False]
        def ask():
            self.status.setStringValue_('Waiting for tool approval…')
            alert=A.NSAlert.alloc().init();alert.setIcon_(A.NSApp().applicationIconImage())
            alert.setMessageText_(f'Run MCP tool: {name}?')
            alert.setInformativeText_(json.dumps(args,indent=2,ensure_ascii=False))
            alert.addButtonWithTitle_('Cancel');alert.addButtonWithTitle_('Run')
            try:answer[0]=alert.runModal()==A.NSAlertSecondButtonReturn
            finally:self.status.setStringValue_('Working…');event.set()
        AppHelper.callAfter(ask);event.wait(180)
        return answer[0]

    @objc.python_method
    def work(self,prompt):
        try:
            history,proposal=asyncio.run(run_agent(self.owner.store,self.history,prompt,self.approve))
            content=history[-1].content
            if not isinstance(content,str):content=json.dumps(content,ensure_ascii=False)
            AppHelper.callAfter(self.complete,history,proposal,content,False)
        except Exception as error:
            import traceback
            traceback.print_exc()
            AppHelper.callAfter(self.complete,self.history,[],error_message(error),True)

    @objc.python_method
    def complete(self,history,proposal,content,failed=False):
        self.history=history;self.proposal=proposal;self.set_busy(False)
        self.append(content,'Error' if failed else 'Assistant')
        self.review_title.setStringValue_(f'{len(proposal)} pending changes' if proposal else 'No pending changes')
        self.review.setString_('\n'.join(f"{p['date']}    {p['previous'].replace('_',' ')} → {p['status'].replace('_',' ')}" for p in proposal))
        self.window.makeFirstResponder_(self.input)

    def apply_(self,sender):
        if self.busy or not self.proposal:return
        alert=A.NSAlert.alloc().init();alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Apply attendance changes?')
        alert.setInformativeText_('\n'.join(f"{p['date']}: {p['previous']} → {p['status']}" for p in self.proposal))
        alert.addButtonWithTitle_('Cancel');alert.addButtonWithTitle_('Apply')
        if alert.runModal()!=A.NSAlertSecondButtonReturn:return
        try:
            apply_proposal(self.owner.store,self.proposal)
            self.proposal=[];self.apply.setEnabled_(False);self.review.setString_('')
            self.review_title.setStringValue_('Changes saved')
            self.owner.refresh_date();self.owner.render_dashboard()
            self.append('Changes saved. Ask for a fresh report to see updated results.');self.history=[]
        except Exception as error:self.owner.error(error)

def configure(owner):
    from .ui import label
    from .core import load_settings,save_settings
    config=configuration(owner.store.directory)
    alert=A.NSAlert.alloc().init();alert.setIcon_(A.NSApp().applicationIconImage())
    alert.setMessageText_('Assistant settings')
    alert.setInformativeText_('Optional. Secrets use macOS Keychain. MCP JSON supports stdio commands or HTTP URLs. Local MCP commands run with your user permissions.')
    for title in ['Save & enable','Cancel','Disable']:alert.addButtonWithTitle_(title)
    view=A.NSView.alloc().initWithFrame_(((0,0),(560,340)))
    fields=[]
    for name,y,value,secure in [('Base URL',300,config.get('base_url','https://api.openai.com/v1'),False),('Model',260,config.get('model',''),False),('API key',220,'',True)]:
        view.addSubview_(label(name,0,y,90))
        field=(A.NSSecureTextField if secure else A.NSTextField).alloc().initWithFrame_(((95,y),(465,26)))
        field.setStringValue_(value);view.addSubview_(field);fields.append(field)
    fields[2].setPlaceholderString_('Blank keeps existing key')
    view.addSubview_(label('MCP connections JSON (optional)',0,182,550))
    scroll=A.NSScrollView.alloc().initWithFrame_(((0,0),(560,180)));scroll.setHasVerticalScroller_(True)
    text=A.NSTextView.alloc().initWithFrame_(((0,0),(560,180)));text.setRichText_(False)
    text.setVerticallyResizable_(True)
    try:servers=credentials().get_password(SERVICE,'mcp-connections') or '{}'
    except Exception:servers='{}'
    text.setString_(servers);scroll.setDocumentView_(text);view.addSubview_(scroll)
    alert.setAccessoryView_(view)
    result=alert.runModal()
    try:
        if result==A.NSAlertFirstButtonReturn:
            save_configuration(owner.store.directory,fields[0].stringValue(),fields[1].stringValue(),fields[2].stringValue(),json.loads(text.string()))
        elif result==A.NSAlertThirdButtonReturn:
            settings=load_settings(owner.store.directory)
            settings['assistant']={**settings.get('assistant',{}),'enabled':False}
            save_settings(settings,owner.store.directory)
        owner.refresh_date()
    except Exception as error:owner.error(error)
