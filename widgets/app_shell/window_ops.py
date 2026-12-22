from PySide6.QtWidgets import QSplitter, QMessageBox, QApplication, QWidget
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
import traceback

def close_current_tab(main_window):
    index = main_window.tab_widget.currentIndex()
    if index != -1:
        main_window.close_tab(index, prompt=True)


def close_all_tabs(main_window):
    initial_count = main_window.tab_widget.count()
    if initial_count == 0:
        main_window.add_tab()
        return

    # Check confirm_tab_close preference
    if getattr(main_window, "confirm_tab_close", False) is True:
        parent_widget = main_window if isinstance(main_window, QWidget) else None
        confirm = QMessageBox.question(
            parent_widget,
            "Close All Tabs",
            "Are you sure you want to close all open tabs?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

    results_mgr = getattr(main_window, "results_manager", None)
    if results_mgr and hasattr(results_mgr, "check_unsaved_changes_before_action"):
        for i in range(initial_count):
            tab = main_window.tab_widget.widget(i)
            if tab and not results_mgr.check_unsaved_changes_before_action(tab, "closing this worksheet"):
                return

    main_window.add_tab()
    for _ in range(initial_count):
        main_window.close_tab(0, prompt=False)
    main_window.status.showMessage("All tabs closed. New worksheet opened.", 3000)


def close_tab(main_window, index, prompt=True):
    wm = main_window.worksheet_manager
    tab = main_window.tab_widget.widget(index)
    if not tab:
        return False

    results_mgr = getattr(tab, "_results_manager", None) or getattr(main_window, "results_manager", None)
    if results_mgr and hasattr(results_mgr, "check_unsaved_changes_before_action"):
        if not results_mgr.check_unsaved_changes_before_action(tab, "closing this worksheet"):
            return False

    # Check confirm_tab_close preference
    if prompt and getattr(main_window, "confirm_tab_close", False) is True:
        tab_title = main_window.tab_widget.tabText(index) or "this tab"
        parent_widget = main_window if isinstance(main_window, QWidget) else None
        confirm = QMessageBox.question(
            parent_widget,
            "Close Tab",
            f"Are you sure you want to close '{tab_title}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return False

    # If closing the only tab, add a new one first so the workspace stays functional
    if main_window.tab_widget.count() == 1:
        main_window.add_tab()
        index = 0

    if tab in wm.running_queries:
        wm.running_queries[tab].cancel()
        del wm.running_queries[tab]
        if not wm.running_queries:
            main_window.cancel_action.setEnabled(False)
    if tab in wm.tab_timers:
        wm.tab_timers[tab]["timer"].stop()
        if "timeout_timer" in wm.tab_timers[tab]:
            wm.tab_timers[tab]["timeout_timer"].stop()
        del wm.tab_timers[tab]

    if tab in wm.tab_transactions:
        try:
            wm.tab_transactions[tab].rollback()
        except Exception:
            pass
        del wm.tab_transactions[tab]
    wm.tab_autocommit.pop(tab, None)
    wm.tab_dbms_output.pop(tab, None)
    if hasattr(tab, "_dbms_poll_timer") and tab._dbms_poll_timer:
        tab._dbms_poll_timer.stop()

    if hasattr(main_window, "results_manager"):
        main_window.results_manager.cleanup_tab_resources(tab)

    if hasattr(tab, "cleanup"):
        tab.cleanup()
    ai_panel = getattr(tab, "ai_chat_panel", None)
    if ai_panel and hasattr(ai_panel, "cleanup"):
        ai_panel.cleanup()
    if tab is getattr(main_window, "dashboard_widget", None):
        main_window.dashboard_widget = None
    main_window.tab_widget.removeTab(index)
    main_window.renumber_tabs()
    tab.deleteLater()
    if hasattr(wm, "_update_transaction_button_states"):
        wm._update_transaction_button_states()
    return True


def reset_layout(main_window):
    try:
        # Always maximize the window on layout restore
        main_window.toggle_maximize() if not getattr(main_window, "_is_maximized", False) else None

        # 1. Reset Splitter Sizes
        main_window.main_splitter.setSizes([280, 920])
        if hasattr(main_window, 'connection_manager'):
            cm = main_window.connection_manager
            if hasattr(cm, 'vertical_splitter'):
                cm.vertical_splitter.setSizes([240, 360])

            # 2. Collapse DB Explorer Trees
            if hasattr(cm, 'tree'):
                cm.tree.collapseAll()
            if hasattr(cm, 'schema_tree'):
                cm.schema_tree.collapseAll()
            if hasattr(cm, 'schema_model'):
                cm.schema_model.clear()
                cm.schema_model.setHorizontalHeaderLabels(["Database Schema"])

        # 3. Close all tabs and ensure a single fresh worksheet remains
        main_window.add_tab()
        while main_window.tab_widget.count() > 1:
            if not main_window.close_tab(0):
                break

        # 4. Reset Current Tab Splitter
        current_tab = main_window.tab_widget.currentWidget()
        if current_tab:
            tab_splitter = current_tab.findChild(QSplitter, "tab_vertical_splitter")
            if tab_splitter:
                tab_splitter.setSizes([300, 300])

        main_window.status.showMessage("Layout reset: Explorer collapsed, extra tabs closed, and sizes restored.", 4000)
    except Exception as e:
        main_window.status.showMessage(f"Error resetting layout: {e}", 5000)
        traceback.print_exc()


def reset_to_dashboard(main_window):
    try:
        if not getattr(main_window, "_is_maximized", False):
            main_window.toggle_maximize()
        main_window.main_splitter.setSizes([280, 920])
        if hasattr(main_window, 'connection_manager'):
            cm = main_window.connection_manager
            if hasattr(cm, 'vertical_splitter'):
                cm.vertical_splitter.setSizes([240, 360])

        # Add dashboard tab first
        main_window.add_dashboard_tab()

        main_window.status.showMessage("Layout reset to Dashboard.", 4000)
    except Exception as e:
        main_window.status.showMessage(f"Error resetting layout: {e}", 5000)
        traceback.print_exc()


def toggle_maximize(main_window):
    """Toggle between maximized and normal state for a frameless window.

    ``showMaximized()`` on a frameless window expands to the full monitor
    rectangle (covering the taskbar).  Instead we manually move/resize the
    window to ``QScreen.availableGeometry()``, which excludes the taskbar,
    and track the state ourselves via ``_is_maximized``.
    """
    if getattr(main_window, "_is_maximized", False):
        # Restore to the geometry saved before maximizing
        pre = getattr(main_window, "_pre_max_geometry", None)
        if pre is not None:
            main_window.setGeometry(pre)
        else:
            main_window.showNormal()
        main_window._is_maximized = False
        main_window.maximize_action.setText("Maximize")
    else:
        # Save current normal geometry before expanding
        main_window._pre_max_geometry = main_window.geometry()
        screen = (
            QApplication.screenAt(main_window.geometry().center())
            or QApplication.primaryScreen()
        )
        avail = screen.availableGeometry()
        
        # If the taskbar is auto-hidden, availableGeometry equals the full screen.
        # A frameless window sized exactly to the screen enters 'exclusive fullscreen'
        # mode on Windows, which blocks the auto-hidden taskbar from popping up.
        # We subtract 1 pixel to prevent exclusive mode.
        if avail == screen.geometry():
            avail.setHeight(avail.height() - 1)
            
        main_window.setGeometry(avail)
        main_window._is_maximized = True
        main_window.maximize_action.setText("Restore")
    if hasattr(main_window, "_title_bar"):
        main_window._title_bar.update_maximize_button()
    # Icon update is handled by title_bar.update_maximize_button() using
    # pre-cached icons — do not call qta.icon() here to avoid stutter.


def open_help_url(main_window, url_string):
    if not QDesktopServices.openUrl(QUrl(url_string)):
        QMessageBox.warning(main_window, "Open URL", f"Could not open URL: {url_string}")


def update_thread_pool_status(main_window):
    pools = [
        pool
        for pool in (
            getattr(main_window, "thread_pool", None),
            getattr(main_window, "schema_thread_pool", None),
            getattr(main_window, "export_thread_pool", None),
        )
        if pool is not None
    ]
    active = sum(pool.activeThreadCount() for pool in pools)
    max_threads = sum(pool.maxThreadCount() for pool in pools)
    main_window.thread_pool_status_label.setText(
        f"ThreadPool: {active} active of {max_threads}"
    )
