import { Navigate, Route, Routes } from "react-router-dom"
import EditorPage from "./EditorPage"
import ProjectListPage from "./ProjectListPage"

export default function App() {
  return (
    <div className="standalone-app">
      <Routes>
        <Route path="/" element={<ProjectListPage />} />
        <Route path="/projects/:projectId" element={<EditorPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </div>
  )
}
