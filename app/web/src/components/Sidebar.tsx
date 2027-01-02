import { memo, useState } from "react";
import { MOCK, isDesktopHost, isMockMode, pickFolderNative } from "../api/bridge";
import { mockApi } from "../api/client";
import type { Agent, Chat, Project } from "../api/types";
import { ru } from "../i18n/ru";
import { IconClose, IconFolder, IconPlus } from "./Icons";

interface SidebarProps {
  open: boolean;
  projects: readonly Project[];
  chats: readonly Chat[];
  agents: readonly Agent[];
  activeChatId: string | null;
  onClose: () => void;
  onSelectChat: (chatId: string) => void;
  onCreateChat: (projectId: string) => Promise<void>;
  onAddProject: (path: string) => Promise<void>;
}

export const Sidebar = memo(function Sidebar({
  open,
  projects,
  chats,
  agents,
  activeChatId,
  onClose,
  onSelectChat,
  onCreateChat,
  onAddProject,
}: SidebarProps) {
  const [addingProject, setAddingProject] = useState(false);
  const [folderPath, setFolderPath] = useState("");
  const [projectErr, setProjectErr] = useState<string | null>(null);
  const [mockOpen, setMockOpen] = useState(false);

  const visibleChats = chats.filter((c) => !c.deleted_at);
  const trashedCount = chats.filter((c) => Boolean(c.deleted_at)).length;

  const handleOpenFolder = async () => {
    if (isDesktopHost()) {
      const picked = await pickFolderNative();
      if (!picked) return;
      setProjectErr(null);
      try {
        await onAddProject(picked);
      } catch (err) {
        setProjectErr(err instanceof Error ? err.message : "Не удалось открыть папку");
      }
      return;
    }
    setAddingProject((prev) => !prev);
    setProjectErr(null);
  };

  const submitFolder = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = folderPath.trim();
    if (!trimmed) return;
    setProjectErr(null);
    try {
      await onAddProject(trimmed);
      setFolderPath("");
      setAddingProject(false);
    } catch (err) {
      setProjectErr(err instanceof Error ? err.message : "Не удалось открыть папку");
    }
  };

  const agentTitle = (id: string) => agents.find((a) => a.id === id)?.title ?? id;

  return (
    <>
      <div
        className={`sidebar-backdrop ${open ? "open" : ""}`}
        onClick={onClose}
        aria-hidden="true"
      />
      <aside className={`sidebar ${open ? "open" : ""}`} aria-label={ru.sidebar.title}>
        <div className="sidebar-head">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">
              N
            </span>
            <span>{ru.appName}</span>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon sidebar-close-btn"
            aria-label={ru.sidebar.closeMenu}
            onClick={onClose}
          >
            <IconClose />
          </button>
        </div>

        <div className="sidebar-actions">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={projects.length === 0}
            onClick={() => {
              const first = projects[0];
              if (first) void onCreateChat(first.id);
            }}
          >
            <IconPlus size={14} />
            {ru.sidebar.newChat}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void handleOpenFolder()}
          >
            <IconFolder size={13} />
            {ru.sidebar.addProject}
          </button>
        </div>

        {addingProject && (
          <form className="add-project-form" onSubmit={(e) => void submitFolder(e)}>
            <input
              type="text"
              className="input"
              placeholder={ru.sidebar.addProjectPlaceholder}
              value={folderPath}
              onChange={(e) => setFolderPath(e.target.value)}
              autoFocus
            />
            {projectErr && <span className="composer-error">{projectErr}</span>}
            <div className="add-project-row">
              <button type="submit" className="btn btn-primary btn-sm">
                {ru.sidebar.addProjectSubmit}
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setAddingProject(false)}
              >
                {ru.cancel}
              </button>
            </div>
          </form>
        )}

        {!addingProject && projectErr && (
          <p className="composer-error" role="alert">
            {projectErr}
          </p>
        )}

        <nav className="sidebar-scroll" aria-label="Список чатов">
          {projects.length === 0 && <p className="turn-time">{ru.sidebar.noProjects}</p>}

          {projects.map((project) => {
            const projectChats = visibleChats
              .filter((c) => c.project_id === project.id)
              .sort((a, b) => b.updated_at.localeCompare(a.updated_at));

            return (
              <div key={project.id} className="project-group">
                <div className="project-header">
                  <span className="project-title" title={project.path}>
                    <IconFolder size={13} />
                    <span className="project-name">{project.name}</span>
                    {!project.trusted && (
                      <span className="badge-untrusted">{ru.sidebar.untrustedBadge}</span>
                    )}
                  </span>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-label={`${ru.sidebar.newChat} в ${project.name}`}
                    title={`${ru.sidebar.newChat} в ${project.name}`}
                    onClick={() => void onCreateChat(project.id)}
                  >
                    <IconPlus size={13} />
                  </button>
                </div>

                {projectChats.length === 0 ? (
                  <p className="turn-time">{ru.sidebar.noChats}</p>
                ) : (
                  <ul className="chat-nav-list">
                    {projectChats.map((chat) => (
                      <li key={chat.id}>
                        <button
                          type="button"
                          className="chat-nav-item"
                          aria-current={chat.id === activeChatId ? "page" : undefined}
                          onClick={() => {
                            onSelectChat(chat.id);
                            onClose();
                          }}
                        >
                          <span
                            className={`state-dot ${chat.state}`}
                            title={ru.chatState[chat.state]}
                            aria-hidden="true"
                          />
                          <span className="chat-nav-main">
                            <span className="chat-nav-title">{chat.title || ru.chat.untitled}</span>
                            <span className="chat-nav-meta">
                              {agentTitle(chat.agent)}
                              {chat.state !== "idle" ? ` · ${ru.chatState[chat.state]}` : ""}
                            </span>
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          {trashedCount > 0 && (
            <span className="turn-time">{ru.sidebar.trash(trashedCount)}</span>
          )}

          {MOCK && isMockMode() && (
            <>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                aria-expanded={mockOpen}
                onClick={() => setMockOpen((v) => !v)}
              >
                {ru.sidebar.mockTrigger}
              </button>
              {mockOpen && (
                <div className="mock-menu">
                  <div className="mock-menu-grid">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() =>
                        void mockApi.triggerScenario("disconnect", {
                          seconds: 4,
                          chat_id: activeChatId,
                        })
                      }
                    >
                      Обрыв (4 с)
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() =>
                        void mockApi.triggerScenario("unknown_event", {
                          chat_id: activeChatId,
                        })
                      }
                    >
                      Неизв. событие
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() =>
                        void mockApi.triggerScenario("notice", {
                          chat_id: activeChatId,
                          code: "unpushed",
                        })
                      }
                    >
                      W6 GitHub
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  );
});
